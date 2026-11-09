"""W2-D5：全栈集成测试。

目标不是重复测单个函数，而是把「HTTP 路由 -> 依赖注入 -> LLMClient
-> FallbackChain -> MockProvider -> Pydantic 响应」整条链路串起来跑一遍。
这样一旦中间某一层的接口签名变了，集成测试会先报警。

假网络由 conftest 的 `client_with` 夹具提供（真链路 + MockProvider + 假 httpx）。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient


def _sse_events(lines: list[str]) -> list[dict[str, Any]]:
    """把 SSE 文本行解析成 JSON 事件；跳过空行和 [DONE]。"""
    events: list[dict[str, Any]] = []
    for line in lines:
        if not line.startswith("data: "):
            continue
        payload = line[len("data: ") :].strip()
        if payload == "[DONE]":
            continue
        events.append(json.loads(payload))
    return events


def test_openapi_exposes_public_endpoints(client_with: Callable[..., TestClient]) -> None:
    """OpenAPI 只暴露 API 路由，不把 HTML 首页混进接口文档。"""
    client = client_with()
    response = client.get("/openapi.json")
    assert response.status_code == 200

    paths = response.json()["paths"]
    assert "/healthz" in paths
    assert "/v1/chat/completions" in paths
    assert "/v1/extract" in paths
    assert "/" not in paths


def test_full_stack_non_stream_chat(client_with: Callable[..., TestClient]) -> None:
    """非流式对话：走完整的路由 + 核心链路 + 响应组装。"""
    client = client_with(content="集成测试")
    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "你好"}], "stream": False},
    )
    assert response.status_code == 200

    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["model"] == "deepseek/deepseek-flash"
    assert body["provider"] == "mock"
    assert body["choices"][0]["message"]["content"] == "集成测试"
    assert body["id"] == response.headers["X-Request-ID"]


def test_full_stack_stream_chat(client_with: Callable[..., TestClient]) -> None:
    """流式对话：MockProvider 按字符产块，SSE 端点逐块转发。"""
    client = client_with(content="流式")
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "你好"}], "stream": True},
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = [line for line in response.iter_lines() if line]

    assert lines[-1] == "data: [DONE]"
    events = _sse_events(lines)
    # 收尾多一帧只带 usage 的 chunk（choices 为空），所以文本帧要先滤出来。
    text_events = [event for event in events if event["choices"]]
    usage_events = [event for event in events if not event["choices"]]

    text = "".join(event["choices"][0]["delta"].get("content", "") for event in text_events)
    assert text == "流式"
    assert all(event["object"] == "chat.completion.chunk" for event in events)

    # 流式也要把真实 usage 交回客户端，否则前端无从显示 token 与成本。
    assert len(usage_events) == 1
    assert usage_events[0]["usage"]["prompt_tokens"] == 5
    assert usage_events[0]["usage"]["completion_tokens"] == 3


def test_full_stack_extract(client_with: Callable[..., TestClient]) -> None:
    """结构化抽取：真实 LLMClient + MockProvider 返回 JSON，再经 Pydantic 校验。"""
    client = client_with(content='{"name": "张三", "age": 30}')
    response = client.post(
        "/v1/extract",
        json={
            "text": "张三今年 30 岁。",
            "schema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "age": {"type": "integer"},
                },
                "required": ["name", "age"],
            },
        },
    )
    assert response.status_code == 200

    body = response.json()
    assert body["object"] == "extraction"
    assert body["data"] == {"name": "张三", "age": 30}
    assert body["id"] == response.headers["X-Request-ID"]

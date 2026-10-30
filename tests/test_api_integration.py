"""W2-D5：全栈集成测试。

目标不是重复测单个函数，而是把「HTTP 路由 -> 依赖注入 -> LLMClient
-> FallbackChain -> MockProvider -> Pydantic 响应」整条链路串起来跑一遍。
这样一旦中间某一层的接口签名变了，集成测试会先报警。
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab.api.deps import get_client
from lab.api.main import create_app
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.router import Deployment
from lab.providers.mock import MockProvider


class _FakeHTTPResponse:
    """`BaseProvider.complete()` 只依赖 `raise_for_status()` 和 `json()`。"""

    status_code = 200

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return {}


class _FakeHTTPClient:
    """替换 `lab.providers.base.httpx.Client`，让 MockProvider 不发真实网络请求。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def __enter__(self) -> _FakeHTTPClient:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def post(self, *args: Any, **kwargs: Any) -> _FakeHTTPResponse:
        return _FakeHTTPResponse()


@pytest.fixture(autouse=True)
def _patch_httpx(monkeypatch: pytest.MonkeyPatch) -> None:
    """集成测试仍然离线：MockProvider 的模板方法里不能真的连 mock.local。"""
    monkeypatch.setattr("lab.providers.base.httpx.Client", _FakeHTTPClient)


def _settings() -> Settings:
    """构造测试配置：只需要一个假的 API Key，不会真的联网。"""
    return Settings.model_validate({"LLM_API_KEY": "sk-test"})


def _client_with(content: str = "mock response") -> TestClient:
    """构造完整 App，并用真实 LLMClient + MockProvider 替换依赖。"""
    app = create_app()
    llm = LLMClient(
        # 用真实存在的价格键，避免 MockProvider 的 estimate_cost 查不到价格；
        # provider 仍然是 mock，模型名只影响成本计算和响应字段。
        [Deployment(MockProvider(content=content), "deepseek/deepseek-flash")],
        settings=_settings(),
    )
    app.dependency_overrides[get_client] = lambda: llm
    return TestClient(app)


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


def test_openapi_exposes_public_endpoints() -> None:
    """OpenAPI 只暴露 API 路由，不把 HTML 首页混进接口文档。"""
    client = _client_with()
    response = client.get("/openapi.json")
    assert response.status_code == 200

    paths = response.json()["paths"]
    assert "/healthz" in paths
    assert "/v1/chat/completions" in paths
    assert "/v1/extract" in paths
    assert "/" not in paths


def test_full_stack_non_stream_chat() -> None:
    """非流式对话：走完整的路由 + 核心链路 + 响应组装。"""
    client = _client_with(content="集成测试")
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


def test_full_stack_stream_chat() -> None:
    """流式对话：MockProvider 按字符产块，SSE 端点逐块转发。"""
    client = _client_with(content="流式")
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
    text = "".join(
        event["choices"][0]["delta"].get("content", "") for event in events
    )
    assert text == "流式"
    assert all(event["object"] == "chat.completion.chunk" for event in events)


def test_full_stack_extract() -> None:
    """结构化抽取：真实 LLMClient + MockProvider 返回 JSON，再经 Pydantic 校验。"""
    client = _client_with(content='{"name": "张三", "age": 30}')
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

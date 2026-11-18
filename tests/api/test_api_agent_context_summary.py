"""`/v1/agent/chat` 也要认 `context_summary`。

## 为什么单独一个文件

任务模式的压缩发生在**服务端循环自己持有的历史**里，看起来跟请求体无关 ——
所以很容易漏掉这一侧。但前端同时也在收窄发送窗口：收到 `context_compacted`
就把「已覆盖到第几条」往前推，之后只发剩下的。如果这条路由不把
`context_summary` 注入回去，那些被摘掉的轮次就真的消失了：模型既看不到原文、
也拿不到摘要，**而且不会报错** —— 症状只是「任务跑完一轮之后它忘了前面在做什么」。

这种缺陷没有任何异常、日志、状态码可以抓，只能用「发给上游的 history 里到底
有什么」来断言。所以这里用记录请求体的假客户端。
"""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from lab.agent.compaction import _SUMMARY_PREFIX
from lab.api.deps import get_client, get_usage_ledger
from lab.api.main import create_app
from lab.core.cost import Usage
from lab.core.usage import UsageLedger
from lab.providers.base import LLMResponse


class _RecordingClient:
    """记录每次 `complete` 收到的 history，然后直接给最终回答（不调工具）。"""

    default_model = "deepseek/deepseek-flash"

    def __init__(self) -> None:
        self.histories: list[list[dict[str, Any]]] = []

    def complete(
        self,
        prompt: str | list[dict[str, Any]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        model: str | None = None,
        tools: Any = None,
    ) -> LLMResponse:
        assert isinstance(prompt, list)
        self.histories.append([dict(message) for message in prompt])
        return LLMResponse(
            content="好的",
            model="deepseek-flash",
            provider="deepseek",
            usage=Usage(prompt_tokens=10, completion_tokens=2),
            cost_usd=0.0,
        )


def _run(fake: _RecordingClient, body: dict[str, Any]) -> None:
    app = create_app()
    app.dependency_overrides[get_client] = lambda: fake
    app.dependency_overrides[get_usage_ledger] = lambda: UsageLedger()
    with TestClient(app).stream("POST", "/v1/agent/chat", json=body) as resp:
        assert resp.status_code == 200
        # 必须把流读干净，否则生成器可能还没跑到 `client.complete` 就被关掉。
        for _ in resp.iter_lines():
            pass


def _roles(history: list[dict[str, Any]]) -> list[str]:
    return [str(message.get("role")) for message in history]


def test_context_summary_is_injected_in_the_agent_route() -> None:
    """摘要要插在 system 之后、正文之前。"""
    fake = _RecordingClient()
    _run(
        fake,
        {
            "messages": [{"role": "user", "content": "继续"}],
            "stream": True,
            "context_summary": "用户在做 FizzBuzz，已经跑通了一次",
        },
    )

    assert len(fake.histories) == 1
    history = fake.histories[0]
    # 循环会补默认 system，所以是 [system, 摘要, user]
    assert _roles(history) == ["system", "user", "user"]
    assert history[1]["content"].startswith(_SUMMARY_PREFIX)
    assert "FizzBuzz" in history[1]["content"]
    # 真正的用户消息没被吞掉，且顺序在摘要之后
    assert history[2]["content"] == "继续"


def test_agent_route_without_context_summary_sends_history_untouched() -> None:
    """不传就是原样 —— 不能因为「多一个可选字段」改变老行为。"""
    fake = _RecordingClient()
    _run(fake, {"messages": [{"role": "user", "content": "你好"}], "stream": True})

    assert len(fake.histories) == 1
    history = fake.histories[0]
    assert _roles(history) == ["system", "user"]
    assert history[1]["content"] == "你好"


def test_task_mode_and_context_summary_work_together() -> None:
    """任务模式 `task_mode=true` 与摘要注入互不干扰（真实用法就是这两个一起）。"""
    fake = _RecordingClient()
    _run(
        fake,
        {
            "messages": [{"role": "user", "content": "接着改"}],
            "stream": True,
            "task_mode": True,
            "context_summary": "已经把 report.py 的 rows 改成 buckets",
        },
    )

    history = fake.histories[0]
    assert _roles(history) == ["system", "user", "user"]
    assert "buckets" in history[1]["content"]


def test_summary_reaches_the_wire_as_json() -> None:
    """顺手钉一下：帧里不该出现把摘要塞进 body 的意外（摘要只进请求，不进响应正文）。"""
    fake = _RecordingClient()
    app = create_app()
    app.dependency_overrides[get_client] = lambda: fake
    app.dependency_overrides[get_usage_ledger] = lambda: UsageLedger()

    texts: list[str] = []
    with TestClient(app).stream(
        "POST",
        "/v1/agent/chat",
        json={
            "messages": [{"role": "user", "content": "继续"}],
            "stream": True,
            "context_summary": "早期摘要",
        },
    ) as resp:
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            raw = line[len("data: ") :]
            if not raw.strip() or raw.strip() == "[DONE]":
                continue
            frame = json.loads(raw)
            choices = frame.get("choices")
            if choices:
                texts.append(choices[0]["delta"].get("content") or "")

    assert "".join(texts) == "好的"

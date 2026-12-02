"""任务模式的思考链：事件、帧、落库字段三处都要有测试。

三件事都容易「静默消失」：
- 循环里忘了 yield → 界面上永远没有思考；
- API 层忘了分派 → 帧被当成空正文吞掉（页面一切正常）；
- `StepTrace` 忘了带字段 → 刷新页面后思考消失。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest

from lab.agent.approval import ApprovalBroker
from lab.agent.loop import (
    AgentEvent,
    AgentFinished,
    StepStarted,
    TextDelta,
    ThoughtLogged,
    ToolCallRequested,
    run_agent,
)
from lab.agent.tools import build_default_registry
from lab.api.agent_routes import HEARTBEAT_INTERVAL_S, _agent_sse, _drive_run
from lab.api.agent_runs import AgentRun, AgentRunRegistry
from lab.core.cost import Usage
from lab.core.usage import UsageLedger
from lab.providers.base import LLMResponse, ToolCall


class _ReasoningClient:
    """第一轮：给一段思考 + 一个工具调用；第二轮：给最终回答。"""

    def __init__(self) -> None:
        self.complete_calls = 0

    def complete(self, messages: list[object], **kwargs: object) -> LLMResponse:
        self.complete_calls += 1
        if self.complete_calls == 1:
            return LLMResponse(
                content="",
                model="fake/model",
                provider="fake",
                usage=Usage(prompt_tokens=10, completion_tokens=5),
                reasoning="先把 notes 目录列出来，确认有没有 notes.txt。",
                tool_calls=[
                    ToolCall(id="call-1", name="search_files", arguments='{"query":"notes"}')
                ],
                finish_reason="tool_calls",
            )
        return LLMResponse(
            content="目录里有 notes.txt。",
            model="fake/model",
            provider="fake",
            usage=Usage(prompt_tokens=10, completion_tokens=5),
            finish_reason="stop",
        )

    def stream(self, *args: object, **kwargs: object) -> Iterator[str]:
        yield "目录里有 notes.txt。"


async def test_agent_loop_emits_thought_before_tool_call() -> None:
    """思考事件排在工具调用之前，且落进 `StepTrace.reasoning`（落库字段）。"""
    client = _ReasoningClient()
    events: list[AgentEvent] = []
    async for event in run_agent(
        client=client,  # type: ignore[arg-type]
        registry=build_default_registry(),
        messages=[{"role": "user", "content": "看看 notes 目录"}],
        max_steps=2,
    ):
        events.append(event)

    thoughts = [event for event in events if isinstance(event, ThoughtLogged)]
    assert len(thoughts) == 1
    assert thoughts[0].step == 1
    assert "notes" in thoughts[0].text

    # 位置：紧随 StepStarted(1) 之后、第一条工具调用之前
    types = [type(event).__name__ for event in events]
    step_index = types.index("StepStarted")
    assert types[step_index + 1] == "ThoughtLogged"
    assert types.index("ToolCallRequested") > step_index + 1

    # 落库：轨迹上带着这段思考，刷新页面后还能看到
    finished = [event for event in events if isinstance(event, AgentFinished)][0]
    assert finished.steps[0].reasoning.startswith("先把 notes 目录")
    assert finished.steps[0].to_dict()["reasoning"].startswith("先把 notes 目录")


async def _stream_lines(
    events: AsyncIterator[AgentEvent],
    request: Any,
    *,
    request_id: str = "req-test",
    created: int = 1,
    model: str = "mock-chat",
    ledger: UsageLedger | None = None,
    approvals: ApprovalBroker | None = None,
    interval: float = HEARTBEAT_INTERVAL_S,
) -> list[str]:
    """起一个内联 run，收完订阅端写出的所有行（等价于旧版直接驱动 `_agent_sse`）。"""
    run = AgentRun(request_id=request_id, created=created, model=model)
    registry = AgentRunRegistry()
    task = asyncio.create_task(
        _drive_run(run, events, registry=registry, ledger=ledger, approvals=approvals)
    )
    lines: list[str] = []
    try:
        async for line in _agent_sse(run=run, request=request, interval=interval):
            lines.append(line)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    return lines


def _payloads(lines: list[str]) -> list[dict[str, Any]]:
    """从 `id:` + `data:` 的组合帧里取 payload；心跳与 `[DONE]` 不算。"""
    payloads: list[dict[str, Any]] = []
    for line in lines:
        for part in line.splitlines():
            body = part.removeprefix("data: ")
            if body.startswith("{"):
                payloads.append(json.loads(body))
    return payloads


async def test_agent_sse_emits_thinking_frame_before_tool_call() -> None:
    """`thinking` 帧带 `type`，前端必须在读 `choices` 之前分派它。"""

    async def _events() -> AsyncIterator[AgentEvent]:
        yield StepStarted(step=1)
        yield ThoughtLogged(step=1, text="先算一下 1+1")
        yield ToolCallRequested(
            step=1, call_id="call-1", name="calculate", arguments='{"expression": "1+1"}'
        )
        yield TextDelta(text="答案是 2")

    class _NeverDisconnected:
        async def is_disconnected(self) -> bool:
            return False

    lines = await _stream_lines(
        _events(), _NeverDisconnected(), request_id="req-thinking", ledger=UsageLedger()
    )

    assert lines[-1] == "data: [DONE]\n\n"
    payloads = _payloads(lines)
    assert [payload.get("type") for payload in payloads][:3] == [
        "step_started",
        "thinking",
        "tool_call",
    ]
    thinking = payloads[1]
    assert thinking["text"] == "先算一下 1+1"
    assert thinking["step"] == 1
    assert thinking["id"] == "req-thinking"


@pytest.mark.parametrize("field", ["reasoning_content"])
def test_parse_response_reads_reasoning(field: str) -> None:
    """非流式响应里的 `message.reasoning_content` 要读进 `LLMResponse.reasoning`。"""
    from lab.providers.base import LLMRequest
    from lab.providers.openai_compat import OpenAICompatProvider

    provider = OpenAICompatProvider(base_url="http://127.0.0.1:1/v1", api_key="sk-test")
    response = provider.parse_response(
        {
            "model": "fake/model",
            "choices": [
                {
                    "message": {
                        "content": "好的",
                        "reasoning_content": "先想一下再回答",
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 3, "completion_tokens": 4},
        },
        LLMRequest(messages=[], model="fake/model"),
    )
    assert response.reasoning == "先想一下再回答"
    assert response.content == "好的"

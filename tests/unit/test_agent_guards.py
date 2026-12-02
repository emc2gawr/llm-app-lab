"""W7-D4 补：工具超时与断开检查的回归测试。

这两个都是「静默失效」类问题，只有测试能钉住：

1. **工具超时**：不加超时时，卡住的工具会让请求一直挂着 —— 从外部看是「转圈」，
   日志里没有错误（请求还没结束），几乎不可能通过观察发现。测试直接断言
   「长时间不返回的工具被放弃，且返回可读错误而不是抛异常」。
2. **断开检查**：心跳分支里 `continue` 绕过 `is_disconnected()` 时，行为是
   「客户端已断开、服务端还在跑」。这个只在长步骤 + 客户端断开时出现，手工点
   浏览器基本撞不到。测试用「记录被调几次」的假 request 直接钉住结构。

两个用例都不碰真网络、真数据库。
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from typing import Any

from lab.agent.approval import ApprovalBroker
from lab.agent.loop import AgentEvent, AgentFinished, TextDelta, ToolExecuted, run_agent
from lab.agent.tools import ToolRegistry, ToolResult
from lab.api.agent_routes import HEARTBEAT_INTERVAL_S, _agent_sse, _drive_run
from lab.api.agent_runs import AgentRun, AgentRunRegistry
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.router import Deployment
from lab.core.usage import UsageLedger
from lab.providers.base import ToolCall
from lab.providers.mock import MockProvider


def _settings() -> Settings:
    return Settings.model_validate({})


def _client(provider: MockProvider) -> LLMClient:
    return LLMClient([Deployment(provider, "mock/mock-chat")], settings=_settings())


async def _collect(client: LLMClient, registry: ToolRegistry, **kwargs: Any) -> list[Any]:
    events: list[Any] = []
    async for event in run_agent(
        client=client,
        registry=registry,
        messages=[{"role": "user", "content": "算一下"}],
        **kwargs,
    ):
        events.append(event)
    return events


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


# --------------------------------------------------------------- 工具超时


class _HangingHandler:
    """永不返回的工具，用来验证超时确实生效。

    记录 `cancelled`：超时如果真的取消了协程，`finally` 会跑到；如果只是
    「调用方不等了、协程还在后台跑」，这里会保持 `False` —— 那种超时是假的，
    token 该烧还是烧。
    """

    def __init__(self) -> None:
        self.calls = 0
        self.cancelled = False

    async def __call__(self) -> ToolResult:
        self.calls += 1
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return ToolResult(ok=True, content="不该走到这里")


async def test_hanging_tool_is_abandoned_and_reports_readable_error() -> None:
    """卡住的工具必须被放弃，且结果是给模型看的文本，不是抛异常。

    不这么做时 `run_agent` 会一直等在 `registry.invoke` 上，请求永不结束。
    """
    hang = _HangingHandler()
    registry = ToolRegistry()
    registry.tool(name="slow_tool", description="测试用：会卡住不返回")(hang)

    provider = MockProvider(
        settings=_settings(),
        content="工具超时了，我直接回答。",
        tool_call_rounds=[[ToolCall(id="call-1", name="slow_tool", arguments="{}")]],
    )

    started = time.perf_counter()
    events = await _collect(_client(provider), registry, tool_timeout_s=0.05)
    elapsed = time.perf_counter() - started

    executed = [event for event in events if isinstance(event, ToolExecuted)]
    assert len(executed) == 1
    assert executed[0].ok is False
    assert "超时" in (executed[0].error or "")
    assert "不要用同样的参数重试" in (executed[0].error or "")

    # 超时后循环必须走完，而不是把异常抛给调用方。
    assert isinstance(events[-1], AgentFinished)
    assert events[-1].stop_reason == "final"
    # 关键：协程真被取消了，不是「调用方不等了但工具还在后台跑」。
    assert hang.cancelled is True
    # 0.05s 的超时不该让测试真的等 60s。
    assert elapsed < 10


async def test_tool_timeout_does_not_hide_fast_tools() -> None:
    """超时只影响慢工具；正常工具的结果不能被吃掉。"""
    registry = ToolRegistry()

    @registry.tool(name="fast_tool", description="测试用：立刻返回")
    async def fast_tool() -> ToolResult:
        return ToolResult(ok=True, content="算完了：42")

    provider = MockProvider(
        settings=_settings(),
        content="答案是 42。",
        tool_call_rounds=[[ToolCall(id="call-1", name="fast_tool", arguments="{}")]],
    )

    events = await _collect(_client(provider), registry, tool_timeout_s=30.0)
    executed = [event for event in events if isinstance(event, ToolExecuted)]

    assert len(executed) == 1
    assert executed[0].ok is True
    assert "42" in executed[0].content


# --------------------------------------------------------------- 断开检查


class _CountingRequest:
    """记录 `is_disconnected()` 被调了几次。

    真实 `Request.is_disconnected()` 读的是 ASGI 层已缓存的标志位，便宜到
    可以每次循环都查。这个替身把「被调次数」暴露出来，让「心跳分支绕过了
    检查」这种结构问题变成可断言的。
    """

    def __init__(self, *, disconnected_after: int | None = None) -> None:
        self.calls = 0
        self._after = disconnected_after

    async def is_disconnected(self) -> bool:
        self.calls += 1
        if self._after is None:
            return False
        return self.calls > self._after


def _slow_events() -> AsyncIterator[AgentEvent]:
    """两段各 0.12s 的等待，中间没有产出 —— 心跳一定插得进来。"""

    async def _gen() -> AsyncIterator[AgentEvent]:
        await asyncio.sleep(0.12)
        yield TextDelta(text="第一段")
        await asyncio.sleep(0.12)
        yield TextDelta(text="第二段")

    return _gen()


class _ViewerSpy(ApprovalBroker):
    """记录订阅进出，用来钉住「SSE 连接 = 有人看着」这条语义。"""

    def __init__(self) -> None:
        super().__init__()
        self.entered: list[str] = []
        self.left: list[str] = []

    def viewer_enter(self, run_id: str) -> None:
        super().viewer_enter(run_id)
        self.entered.append(run_id)

    def viewer_leave(self, run_id: str) -> None:
        super().viewer_leave(run_id)
        self.left.append(run_id)


async def test_subscriber_is_counted_as_a_viewer() -> None:
    """订阅期间算「有人看着」；流结束必须减回去，否则审批会永远不进 park、或永远停在 park。"""

    async def _events() -> AsyncIterator[AgentEvent]:
        yield TextDelta(text="嗯")

    spy = _ViewerSpy()
    run = AgentRun(request_id="req-viewer", created=1, model="mock-chat")
    registry = AgentRunRegistry()
    task = asyncio.create_task(
        _drive_run(run, _events(), registry=registry, ledger=None, approvals=None)
    )
    try:
        async for _line in _agent_sse(
            run=run,
            request=_CountingRequest(),  # type: ignore[arg-type]
            interval=0.01,
            approvals=spy,
        ):
            pass
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert spy.entered == [run.run_id]
    assert spy.left == [run.run_id]
    assert spy.viewers(run.run_id) == 0


async def test_disconnect_is_checked_during_heartbeats() -> None:
    """心跳期间必须查断开。

    改之前：`if item is None: yield PING; continue` 让长步骤期间一次都不查，
    实测 11 个心跳里 0 次检查（只在最后真事件到达时查了 1 次）。
    """
    request = _CountingRequest()
    lines = await _stream_lines(_slow_events(), request, interval=0.02)

    pings = sum(1 for line in lines if ": ping" in line)
    # 前提：确实产生了心跳，否则这个用例没覆盖到目标分支。
    assert pings >= 2
    # 核心断言：断开检查次数不少于心跳数 —— 每个心跳都该配一次检查。
    assert request.calls >= pings


async def test_disconnect_stops_the_stream_immediately() -> None:
    """客户端断开后立刻停，而不是把这一轮跑完。

    `disconnected_after=1` 表示第 2 次检查就返回 True。改之前流会把业务事件
    一直产出（检查只在真事件时发生、被心跳跳过了大部分机会）；改之后应该在
    第 2 次检查处就 return。

    事件必须是**真的 `AgentEvent` 实例**（这里是 `TextDelta`）：`_agent_sse`
    按 `isinstance` 分派，裸字符串匹配不到任何分支、不会产出帧 —— 那样写的话
    这个用例在旧代码上也会通过，等于什么都没测。
    """

    async def _gen() -> AsyncIterator[AgentEvent]:
        for index in range(5):
            await asyncio.sleep(0.12)
            yield TextDelta(text=f"片段{index}")

    request = _CountingRequest(disconnected_after=1)
    lines = await _stream_lines(_gen(), request, interval=0.02)

    # 第二个事件起就不该再有任何正文帧被写出去。
    assert not any("片段" in line for line in lines)
    # 断开检查确实被调到了触发条件（第 2 次返回 True）。
    assert request.calls == 2

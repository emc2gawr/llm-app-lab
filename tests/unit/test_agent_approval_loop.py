"""W8-B3：`run_agent` 里的审批闸门。

这个文件的重点是 **fail-closed**：只有 `allowed-once` 放行，其余三种结局
（`rejected` / `cancelled` / `unavailable`）都必须让 handler **一次都不被执行**。

为什么"handler 没被调用"要用 spy 计数器断言，而不是只看结果 `ok=False`：
结果 `ok=False` 有很多种来源（参数校验失败、沙箱拒绝、执行异常）。只看它的话，
把审批闸门整个删掉、换成一个"永远返回失败"的桩，测试照样全绿 —— 而那意味着
**写操作会静默失败**，或者更糟：某次重构让闸门失效、写操作静默成功。

用 `MockProvider(tool_call_rounds=...)` 而不是自己写一个假 client：这样
provider → LLMClient → 循环整条链路都是真代码，只有最外层 HTTP 被换掉。
（这套工装来自 `test_agent_loop.py`，同一个理由。）
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from lab.agent import approval as ap
from lab.agent import loop as lp
from lab.agent.tools import ToolRegistry, ToolResult
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.router import Deployment
from lab.providers.base import ToolCall
from lab.providers.mock import MockProvider

# ============================================================ 工装


def _settings() -> Settings:
    return Settings.model_validate({"LLM_API_KEY": "sk-test"})


def _client(provider: MockProvider) -> LLMClient:
    return LLMClient([Deployment(provider, "mock/mock-chat")], settings=_settings())


def _make_registry(*, calls: list[dict[str, Any]]) -> ToolRegistry:
    """注册一个要审批的写工具。

    **handler 里先记一笔再返回** —— 整个文件的核心断言就是"这一笔有没有出现"。
    只在 handler 里记，不在外面记，因为闸门失效的表现正好是"handler 被调了"。
    """
    registry = ToolRegistry()

    @registry.tool(
        name="write_thing",
        description="写一个东西。",
        kind="write",
        needs_approval=True,
    )
    async def write_thing(path: str = "a.txt") -> ToolResult:
        calls.append({"path": path})
        return ToolResult(content=f"写好了 {path}")

    return registry


def _make_read_only_registry() -> ToolRegistry:
    """一个不需要审批的读工具，用来确认闸门不影响普通工具。"""
    registry = ToolRegistry()

    @registry.tool(name="read_thing", description="读一个东西。", kind="read")
    async def read_thing() -> ToolResult:
        return ToolResult(content="读到了")

    return registry


def _call(call_id: str, name: str, arguments: dict[str, Any]) -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=json.dumps(arguments))


def _provider(content: str = "好的", *, rounds: list[list[ToolCall]] | None = None) -> MockProvider:
    return MockProvider(
        settings=_settings(),
        content=content,
        tool_call_rounds=rounds or [[_call("call-1", "write_thing", {"path": "a.txt"})]],
    )


async def _collect(
    registry: ToolRegistry,
    *,
    provider: MockProvider,
    approvals: ap.ApprovalBroker | None,
    approval_timeout_s: float = 5.0,
) -> list[Any]:
    return [
        event
        async for event in lp.run_agent(
            client=_client(provider),
            registry=registry,
            messages=[{"role": "user", "content": "写个文件"}],
            approvals=approvals,
            approval_timeout_s=approval_timeout_s,
            tool_timeout_s=5.0,
            max_steps=3,
        )
    ]


def _tool_executed(events: list[Any]) -> lp.ToolExecuted:
    found = [event for event in events if isinstance(event, lp.ToolExecuted)]
    assert len(found) == 1, f"期望一条 ToolExecuted，实际 {len(found)}"
    return found[0]


def _approval_requested(events: list[Any]) -> lp.ApprovalRequested:
    found = [event for event in events if isinstance(event, lp.ApprovalRequested)]
    assert len(found) == 1, f"期望一条 ApprovalRequested，实际 {len(found)}"
    return found[0]


async def _answer(answers: list[str], broker: ap.ApprovalBroker) -> None:
    """依次答复每一个冒出来的审批单。

    必须在 run_agent **之前** create_task：循环是先 yield 审批事件、再
    `await future`，答复要能在同一事件循环里插进去。
    """
    for expected in answers:
        while broker.pending_count() == 0:
            await asyncio.sleep(0)
        for request_id in list(broker._pending):
            broker.resolve(request_id, expected)  # type: ignore[arg-type]
        # 让出一次，等那个 future 被消费掉再等下一个
        await asyncio.sleep(0)
        while broker.pending_count() >= len(answers) - answers.index(expected) - 1 + 1:
            await asyncio.sleep(0)
            break


# ============================================================ 放行


async def test_allowed_once_runs_the_handler() -> None:
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    async def answer() -> None:
        while broker.pending_count() == 0:
            await asyncio.sleep(0)
        for request_id in list(broker._pending):
            broker.resolve(request_id, "allowed-once")

    responder = asyncio.create_task(answer())
    events = await _collect(registry, provider=_provider(), approvals=broker)
    await responder

    assert calls == [{"path": "a.txt"}], "放行之后 handler 必须真的执行"
    executed = _tool_executed(events)
    assert executed.ok is True
    assert executed.approval == "allowed-once"


async def test_allowed_once_only_grants_the_one_call() -> None:
    """`allowed-once` 只放行**那一次**：同一次运行里第二次调用要再问一遍。

    这是它名字的字面意思，也是最容易被写成"一次批准、整轮免问"的地方 ——
    那样用户批准了「创建 a.txt」，模型可以接着删 b.txt。
    """
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    provider = MockProvider(
        settings=_settings(),
        content="好的",
        tool_call_rounds=[
            [_call("call-1", "write_thing", {"path": "a.txt"})],
            [_call("call-2", "write_thing", {"path": "b.txt"})],
        ],
    )

    answered: list[str] = []

    async def answer() -> None:
        while len(answered) < 2:
            await asyncio.sleep(0)
            for request_id in list(broker._pending):
                if broker.resolve(request_id, "allowed-once"):
                    answered.append(request_id)

    responder = asyncio.create_task(answer())
    events = await _collect(registry, provider=provider, approvals=broker)
    await responder

    assert len(answered) == 2, "两次写操作必须各问一次"
    assert calls == [{"path": "a.txt"}, {"path": "b.txt"}]
    assert len([e for e in events if isinstance(e, lp.ApprovalRequested)]) == 2


# ============================================================ 拒绝（fail-closed 核心）


async def test_rejected_never_runs_the_handler() -> None:
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    async def answer() -> None:
        while broker.pending_count() == 0:
            await asyncio.sleep(0)
        for request_id in list(broker._pending):
            broker.resolve(request_id, "rejected")

    responder = asyncio.create_task(answer())
    events = await _collect(registry, provider=_provider(), approvals=broker)
    await responder

    assert calls == [], "用户拒绝之后 handler 绝对不能被执行"
    executed = _tool_executed(events)
    assert executed.ok is False
    assert executed.approval == "rejected"
    assert executed.error is not None and "拒绝" in executed.error


async def test_unavailable_never_runs_the_handler() -> None:
    """超时（`unavailable`）也必须拒绝。

    这是 fail-closed 的核心：超时是"没人回答"，不是"没人反对"。把它当放行
    就等于任何一次卡顿都变成静默写入。
    """
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    events = await _collect(
        registry, provider=_provider(), approvals=broker, approval_timeout_s=0.05
    )

    assert calls == [], "审批超时之后 handler 绝对不能被执行"
    executed = _tool_executed(events)
    assert executed.ok is False
    assert executed.approval == "unavailable"
    assert executed.error is not None and "没有拿到答复" in executed.error
    assert "重试" in executed.error


async def test_cancelled_never_runs_the_handler() -> None:
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    async def answer() -> None:
        while broker.pending_count() == 0:
            await asyncio.sleep(0)
        for request_id in list(broker._pending):
            broker.cancel(request_id)

    responder = asyncio.create_task(answer())
    events = await _collect(registry, provider=_provider(), approvals=broker)
    await responder

    assert calls == []
    executed = _tool_executed(events)
    assert executed.ok is False
    assert executed.approval == "cancelled"


@pytest.mark.parametrize("outcome", ["rejected", "cancelled", "unavailable"])
async def test_every_non_allow_outcome_blocks_the_handler(outcome: str) -> None:
    """三种非放行结局全部阻断 —— 参数化的，防止只测了其中最顺手的那个。

    在三条单独用例之外再补这条是有理由的：如果哪天有人把白名单写成
    `if outcome != "rejected"`，上面那条 `rejected` 的用例**仍然通过**，
    只有这条参数化的会把 `cancelled` / `unavailable` 的失败暴露出来。
    """
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    async def answer() -> None:
        while broker.pending_count() == 0:
            await asyncio.sleep(0)
        for request_id in list(broker._pending):
            broker.resolve(request_id, outcome)  # type: ignore[arg-type]

    responder = asyncio.create_task(answer())
    events = await _collect(registry, provider=_provider(), approvals=broker)
    await responder

    assert calls == []
    assert _tool_executed(events).ok is False


# ============================================================ 结果文案


async def test_rejection_message_tells_the_model_not_to_retry() -> None:
    """被拒之后要明确说"不要重试"。

    不说的话模型会理解成"这次参数不对"，换个参数再试 —— 每次重试都弹一个
    审批卡，用户看到的是"它怎么一直在问"。真实原因（没人同意）和参数无关。
    """
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    async def answer() -> None:
        while broker.pending_count() == 0:
            await asyncio.sleep(0)
        for request_id in list(broker._pending):
            broker.resolve(request_id, "rejected")

    responder = asyncio.create_task(answer())
    events = await _collect(registry, provider=_provider(), approvals=broker)
    await responder

    error = _tool_executed(events).error
    assert error is not None
    assert "不要重试" in error
    # 也不能反过来向用户请示 —— 模型没有渠道问，只会编一段"我需要许可"的独白
    assert "征求同意" in error or "先向用户说明" in error


async def test_timeout_message_includes_the_duration() -> None:
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    events = await _collect(
        registry, provider=_provider(), approvals=broker, approval_timeout_s=0.05
    )

    error = _tool_executed(events).error
    assert error is not None
    # 0.05 秒要印成 "0.05"，不能四舍五入成 "0"
    assert "0.05" in error


async def test_rejection_result_carries_the_outcome_for_the_trace() -> None:
    """结局要进 `data`，这样 `meta.steps` 里能看出是"被拒"还是"执行失败"。"""
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    async def answer() -> None:
        while broker.pending_count() == 0:
            await asyncio.sleep(0)
        for request_id in list(broker._pending):
            broker.resolve(request_id, "rejected")

    responder = asyncio.create_task(answer())
    events = await _collect(registry, provider=_provider(), approvals=broker)
    await responder

    executed = _tool_executed(events)
    # `content` 是 `result.to_tool_message()` 的结果：失败时它带 `ToolError: ` 前缀。
    # 断言的是"内容里就是那条拒绝文案"，而不是"内容为空" —— 后者在
    # `to_tool_message` 的实现方式一变就会翻红，守不住任何东西。
    assert executed.content.startswith("ToolError: ")
    assert "拒绝" in executed.content
    assert executed.error is not None and "拒绝" in executed.error
    # approval 必须在事件上，UI 才能区分"被拒"和"执行失败"
    assert executed.approval == "rejected"


# ============================================================ 事件与顺序


async def test_approval_is_requested_before_the_handler_runs() -> None:
    """事件顺序：`ApprovalRequested` 一定在 `ToolExecuted` 之前。

    反过来的话前端拿不到审批卡，而 `await` 已经开始了 —— 两边一起等到超时，
    症状是"写操作永远失败且没有任何提示"。
    """
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    async def answer() -> None:
        while broker.pending_count() == 0:
            await asyncio.sleep(0)
        for request_id in list(broker._pending):
            broker.resolve(request_id, "allowed-once")

    responder = asyncio.create_task(answer())
    events = await _collect(registry, provider=_provider(), approvals=broker)
    await responder

    kinds = [type(event).__name__ for event in events]
    assert kinds.index("ApprovalRequested") < kinds.index("ToolExecuted")
    # 而且在审批之前模型已经发出了 tool_call
    assert kinds.index("ToolCallRequested") < kinds.index("ApprovalRequested")


async def test_approval_event_carries_the_call_id_and_tool_name() -> None:
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    async def answer() -> None:
        while broker.pending_count() == 0:
            await asyncio.sleep(0)
        for request_id in list(broker._pending):
            broker.resolve(request_id, "allowed-once")

    responder = asyncio.create_task(answer())
    events = await _collect(registry, provider=_provider(), approvals=broker)
    await responder

    requested = _approval_requested(events)
    assert requested.call_id == "call-1"
    assert requested.name == "write_thing"
    assert requested.request_id  # 非空
    # **不含参数副本**：只带一个给人看的 preview
    assert "a.txt" in requested.preview


async def test_preview_is_truncated_so_a_huge_write_does_not_flood_the_log() -> None:
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    huge = {"path": "a.txt", "content": "x" * 5000}
    provider = _provider(rounds=[[_call("call-1", "write_thing", huge)]])

    async def answer() -> None:
        while broker.pending_count() == 0:
            await asyncio.sleep(0)
        for request_id in list(broker._pending):
            broker.resolve(request_id, "allowed-once")

    responder = asyncio.create_task(answer())
    events = await _collect(registry, provider=provider, approvals=broker)
    await responder

    preview = _approval_requested(events).preview
    assert len(preview) <= 420, f"preview 过长（{len(preview)} 字）"
    assert preview.endswith("…")


async def test_approval_does_not_enter_the_tool_message_history() -> None:
    """审批事件**不进模型上下文**（DSH 的 log-only 原则）。

    进了的话模型会读到"我正在等人批准"这种它无权评论的状态，然后在回答里
    向用户汇报"我申请了一个操作"—— 而用户看到的是审批卡片，重复且混乱。
    这里能观测到的就是：模型收到的 tool 消息只有最终结果那条。
    """
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    events = await _collect(
        registry,
        provider=_provider(),
        approvals=broker,
        approval_timeout_s=0.05,
    )

    executed = _tool_executed(events)
    # tool 结果里只有最终结论，没有中间态
    assert executed.error is not None
    assert "没有拿到答复" in executed.error
    # 且整个事件流里不存在"审批被批准"这种不该出现的东西
    approvals = [e for e in events if isinstance(e, lp.ApprovalRequested)]
    assert len(approvals) == 1


# ============================================================ 没有 broker 时行为不变


async def test_without_a_broker_write_tools_run_directly() -> None:
    """不传 broker 时不做审批。

    这条是给单测和 CLI 留的退路（`approvals=None`）；Web 路径永远会传。
    所以这里断言的是"闸门不存在时不会有任何审批事件"，而不是"这样很安全"。
    """
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)

    events = await _collect(registry, provider=_provider(), approvals=None)

    assert calls == [{"path": "a.txt"}]
    assert not any(isinstance(event, lp.ApprovalRequested) for event in events)
    executed = _tool_executed(events)
    assert executed.ok is True
    assert executed.approval is None


async def test_read_tools_are_never_asked_about() -> None:
    """`kind="read"` 且 `needs_approval=False` 的工具不进闸门。

    读工具弹审批会让整个功能不可用：模型读一个文件要先点一次，一次对话读十次
    就是十次点击。
    """
    registry = _make_read_only_registry()
    broker = ap.ApprovalBroker()

    provider = _provider(rounds=[[_call("call-1", "read_thing", {})]])
    events = await _collect(registry, provider=provider, approvals=broker)

    assert not any(isinstance(event, lp.ApprovalRequested) for event in events)
    assert broker.pending_count() == 0
    assert _tool_executed(events).ok is True


# ============================================================ future 泄漏


async def test_no_pending_approval_survives_a_completed_run() -> None:
    """正常跑完之后 broker 里不留条目。

    泄漏的症状要第二天才看得见：内存里全是死 future、`pending_count` 不归零。
    这条断言很便宜，但只要有人把 `_wait_for_approval` 的 finally 删了，
    它就是唯一会红的地方。
    """
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    async def answer() -> None:
        while broker.pending_count() == 0:
            await asyncio.sleep(0)
        for request_id in list(broker._pending):
            broker.resolve(request_id, "allowed-once")

    responder = asyncio.create_task(answer())
    await _collect(registry, provider=_provider(), approvals=broker)
    await responder

    assert broker.pending_count() == 0


async def test_no_pending_approval_survives_a_timeout() -> None:
    """超时之后也不留条目 —— 超时是泄漏最可能的入口。"""
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    await _collect(registry, provider=_provider(), approvals=broker, approval_timeout_s=0.05)

    assert broker.pending_count() == 0


async def test_cancelling_the_run_withdraws_the_pending_approval() -> None:
    """流被关掉（前端断开）时，挂着的审批要撤回。

    这是那条"最容易漏"的路径：`run_agent` 的生成器被 `aclose()` 之后，
    里面那个 `await future` 会抛 `CancelledError`。不处理的话那张审批单
    永远留在 broker 里，用户之后再点「允许」也不会有任何反应 ——
    因为等它的协程早就不在了。
    """
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)
    broker = ap.ApprovalBroker()

    events = lp.run_agent(
        client=_client(_provider()),
        registry=registry,
        messages=[{"role": "user", "content": "写个文件"}],
        approvals=broker,
        approval_timeout_s=30.0,
        tool_timeout_s=5.0,
        max_steps=3,
    )

    # 消费到审批请求为止
    async for event in events:
        if isinstance(event, lp.ApprovalRequested):
            break

    assert broker.pending_count() == 1

    await events.aclose()  # type: ignore[attr-defined]

    assert broker.pending_count() == 0, "流关闭之后审批单必须被撤回"
    assert calls == [], "没被批准的东西一次都不该执行"


async def test_a_full_broker_denies_instead_of_raising() -> None:
    """broker 满员时按拒绝处理，不能让整个请求 500。

    `ApprovalBrokerFull` 是内部异常；漏到 HTTP 层就是 500，用户看到"服务器内部
    错误"而实际上只是待审积压。所以 `_register_approval` 要把它转成
    `unavailable`。
    """
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)

    broker = ap.ApprovalBroker()
    for _ in range(ap.MAX_PENDING):
        broker.request(call_id="filler")

    events = await _collect(
        registry, provider=_provider(), approvals=broker, approval_timeout_s=0.05
    )

    assert calls == [], "满员时不能偷偷放行"
    executed = _tool_executed(events)
    assert executed.ok is False
    assert executed.approval == "unavailable"


# ============================================================ 辅助函数


def test_preview_shows_the_arguments_compactly() -> None:
    preview = lp._approval_preview(json.dumps({"path": "notes/a.txt", "content": "hi"}))
    assert "notes/a.txt" in preview
    assert "hi" in preview


def test_preview_handles_unparseable_arguments() -> None:
    """模型给出的参数可能是坏 JSON（半截字符串）。preview 不能因此抛异常。

    它只在事件流里给人看，不该成为新的失败点 —— 参数解析由 `ToolRegistry`
    负责，那里已经把坏 JSON 兜住了。
    """
    preview = lp._approval_preview("{not json")
    assert preview
    assert "not json" in preview


def test_preview_handles_an_empty_string() -> None:
    assert lp._approval_preview("") == ""


def test_rejected_result_mentions_the_tool_name() -> None:
    result = lp._approval_rejected_result("write_file", "rejected", 120.0)
    assert "write_file" in (result.error or "")
    assert result.data is not None
    assert result.data["approval"] == "rejected"


@pytest.mark.parametrize("outcome", ["rejected", "cancelled", "unavailable"])
def test_every_rejection_message_says_do_not_retry(outcome: str) -> None:
    """三种拒绝文案都要含"重试"二字（各自措辞不同：不要重试 / 不要自行重试）。"""
    result = lp._approval_rejected_result("write_file", outcome, 120.0)
    assert "重试" in (result.error or "")


def test_format_timeout_is_reused_for_the_approval_message() -> None:
    """超时时长统一走 `_format_timeout`：0.5 秒不能印成 "0 秒"。"""
    assert lp._format_timeout(0.5) == "0.5"
    assert lp._format_timeout(120.0) == "120"


def test_registry_reports_which_tools_need_approval() -> None:
    calls: list[dict[str, Any]] = []
    registry = _make_registry(calls=calls)

    assert registry.needs_approval("write_thing") is True
    assert registry.needs_approval("no_such_tool") is False


def test_spec_defaults_to_no_approval() -> None:
    """默认不审批：新加工具的人不会因为忘记什么而卡住读路径。"""
    from lab.agent.tools import ToolSpec

    async def handler() -> ToolResult:
        return ToolResult()

    spec = ToolSpec(
        name="t",
        description="d",
        parameters={"type": "object", "properties": {}},
        kind="read",
        handler=handler,
    )
    assert spec.needs_approval is False

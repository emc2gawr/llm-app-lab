"""tests/unit/test_agent_compaction_loop.py —— 循环层的无限步与压缩。

`test_compaction.py` 测的是压缩模块本身（切单元、摘要、注入）。
这个文件测**接进循环之后**的行为，也就是只在真机上才会暴露的那部分：

1. `max_steps=None` 真的不截断 —— 模型一直要工具就一直跑。
2. 主动压缩按「上次实测的 prompt_tokens」触发，且触发后历史真的变短了。
3. 上游报超窗时**当场压一次再重试同一步**，用户看不到这次失败。
4. 压缩失败不能中断任务（降级 + 告诉模型说简短点）。
5. 压缩次数有上限，不会「压了还超 → 再压」把预算烧光。
6. 压缩那次调用的 token 和钱**都记进总账**（否则预算是假账）。
7. **`FallbackChain` 不能把 `ContextWindowExceeded` 降级成通用 ProviderError** ——
   这条是写这个文件时抓到的真 bug，见 `test_overflow_...` 一组。
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

import pytest

from lab.agent.compaction import DEFAULT_COMPACT_TRIGGER_TOKENS
from lab.agent.loop import (
    AgentEvent,
    AgentFinished,
    ContextCompacted,
    UsageReported,
    run_agent,
)
from lab.agent.tools import ToolRegistry, ToolResult
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import ContextWindowExceeded, ProviderError
from lab.core.router import Deployment
from lab.providers.base import LLMRequest, LLMResponse, ToolCall
from lab.providers.mock import MockProvider

#: 这些用例都传 `keep_recent_steps=1`。
#:
#: 生产默认是 3（给模型多留原文），但测试里历史只有几步，留 3 个单元就
#: 「没什么可压」→ `compact_history` 返回 `None` → 压不着，测不到机制。
#: 调小它就是让「三轮工具调用」够压一次，其余逻辑一模一样。
_TIGHT_KEEP = 1

#: 这些用例必须给足 token 预算。
#:
#: 这些用例跑几十步、每步报的 token 又少，**总累计**很容易先撞上预算就
#: 退出循环 —— 那样压缩一次都不会触发，断言全是假失败。生产默认是 100 万，
#: 量级对得上；测试里显式给更大一个值才测得稳。
_ROOMY_BUDGET = 10_000_000


def _settings() -> Settings:
    return Settings.model_validate({"LLM_API_KEY": "sk-test"})


def _noop_registry() -> ToolRegistry:
    """一个只有 `ping` 的注册表：循环不需要真工具也能跑到压缩逻辑。"""
    registry = ToolRegistry()

    @registry.tool(name="ping", description="探活")
    async def ping() -> ToolResult:
        return ToolResult(content="pong")

    return registry


class _Round(TypedDict, total=False):
    """一轮脚本响应的形状。

    用 `TypedDict` 而不是 `dict[str, Any]`：后者在 mypy 眼里所有键都是
    `Any`，`spec["error"]` 会被当成「不是异常」，`spec["calls"]` 会被当成
    「不是 ToolCall 列表」—— 五条报错里四条都是这么来的。
    """

    kind: Literal["text", "tools", "error"]
    #: `kind="error"` 时抛出它（模拟上游故障 / 超窗）。
    error: Exception
    #: `kind="tools"` 时返回的工具调用。
    calls: list[ToolCall]
    #: 这一轮报告的用量（压缩触发条件就看它的 `prompt_tokens`）。
    usage: Usage
    #: `kind="text"` 时的正文。
    content: str


def _round(
    kind: Literal["text", "tools", "error"],
    *,
    calls: list[ToolCall] | None = None,
    usage: Usage | None = None,
    content: str = "",
    error: Exception | None = None,
) -> _Round:
    """构造一个 `_Round`。给默认值是为了让 `"kind": "text"` 这种写法也能通过。"""
    spec: _Round = {"kind": kind}
    if calls is not None:
        spec["calls"] = calls
    if usage is not None:
        spec["usage"] = usage
    if content:
        spec["content"] = content
    if error is not None:
        spec["error"] = error
    return spec


class _ScriptedProvider(MockProvider):
    """可以精确控制每一轮返回什么、报多少 token 的 provider。

    比 `MockProvider(tool_call_rounds=...)` 多两件事，都是测压缩必须的：

    - **每轮独立的 usage**：压缩的触发条件就是 `prompt_tokens`，
      固定值测不出来「越过阈值」这件事。
    - **按需抛 `ContextWindowExceeded`**：模拟上游 400，而不只是普通报错。

    同时它是**真正离线**的：所有分支都自己构造 `LLMResponse`，
    不会走到父类的模板方法（那条路会真去解析 `mock.local`）。
    """

    name = "scripted"

    def __init__(self, rounds: list[_Round], *, usage: Usage | None = None) -> None:
        super().__init__(_settings(), content="done", tool_call_rounds=[[]])
        self._rounds: list[_Round] = list(rounds)
        self._usage = usage or Usage(prompt_tokens=100, completion_tokens=10)
        self.calls: list[LLMRequest] = []

    def complete(self, req: LLMRequest) -> LLMResponse:
        self.calls.append(req)
        spec: _Round = self._rounds.pop(0) if self._rounds else _round("text")
        kind = spec["kind"]
        usage = spec.get("usage") or self._usage

        if kind == "error":
            raise spec["error"]

        if kind == "tools":
            return LLMResponse(
                content="",
                model=req.model,
                provider=self.name,
                usage=usage,
                tool_calls=list(spec.get("calls") or ()),
                finish_reason="tool_calls",
            )
        # 摘要请求也走这里：正文非空，否则压缩会判定为失败。
        return LLMResponse(
            content=spec.get("content") or "早期步骤摘要",
            model=req.model,
            provider=self.name,
            usage=usage,
            finish_reason="stop",
        )


_counter = 0


def _call() -> ToolCall:
    """每次给不同参数。

    重复拦截按 `(工具名, 参数)` 连续计数判断（`max_repeats`），测试里若每轮
    都发一模一样的调用，第 3 轮就会被拦下 —— 这里测的是无限步与压缩，
    不该被另一条护栏干扰。
    """
    global _counter
    _counter += 1
    return ToolCall(id=f"call-{_counter}", name="ping", arguments=f'{{"n":{_counter}}}')


def _tools_round(usage: Usage | None = None) -> _Round:
    return _round("tools", calls=[_call()], usage=usage)


def _client(provider: MockProvider) -> LLMClient:
    return LLMClient([Deployment(provider, "scripted/scripted-chat")], settings=_settings())


async def _collect(
    provider: MockProvider, *, registry: ToolRegistry | None = None, **kwargs: Any
) -> list[AgentEvent]:
    events: list[AgentEvent] = []
    async for event in run_agent(
        client=_client(provider),
        registry=registry or _noop_registry(),
        messages=[{"role": "user", "content": "把脚本跑通"}],
        **kwargs,
    ):
        events.append(event)
    return events


def _finished(events: list[AgentEvent]) -> AgentFinished:
    found = [event for event in events if isinstance(event, AgentFinished)]
    assert len(found) == 1, "必须恰好有一个 AgentFinished"
    return found[0]


def _compactions(events: list[AgentEvent]) -> list[ContextCompacted]:
    return [event for event in events if isinstance(event, ContextCompacted)]


# ---------------------------------------------------------------- 无限步


@pytest.mark.asyncio
async def test_max_steps_none_keeps_going_until_the_model_stops() -> None:
    """`max_steps=None` 必须真的不截断。

    60 步远超任何一个写死的数字（6 / 12 / 30）—— 如果哪天有人给循环偷偷
    加回上界，这条会第一个红。
    """
    rounds: list[_Round] = [_tools_round() for _ in range(60)]
    rounds.append(_round("text", content="做完了"))

    events = await _collect(_ScriptedProvider(rounds), max_steps=None, token_budget=10_000_000)
    finished = _finished(events)

    assert finished.stop_reason == "final"
    # `steps` 是每步的 trace 列表，不是计数
    assert len(finished.steps) == 61
    assert finished.content == "做完了"


@pytest.mark.asyncio
async def test_max_steps_none_still_respects_the_token_budget() -> None:
    """无限步不等于无限花钱 —— token 预算必须还能拉闸。

    没有这道闸，模型进入死循环（反复读同一个大文件）会一直烧到用户
    手动停止为止。
    """
    heavy = Usage(prompt_tokens=9_000, completion_tokens=1_000)
    rounds: list[_Round] = [_tools_round(heavy) for _ in range(50)]

    events = await _collect(_ScriptedProvider(rounds), max_steps=None, token_budget=30_000)
    finished = _finished(events)

    assert finished.stop_reason == "token_budget"
    assert len(finished.steps) < 50, "预算该在跑完之前就拦住"


@pytest.mark.asyncio
async def test_stop_reason_never_says_max_steps_when_unbounded() -> None:
    """不设上限时不该出现 `max_steps` 这个停止原因（它描述的是已取消的概念）。"""
    rounds: list[_Round] = [_tools_round() for _ in range(5)]
    rounds.append(_round("text", content="好了"))

    events = await _collect(_ScriptedProvider(rounds), max_steps=None)
    assert _finished(events).stop_reason == "final"


# ---------------------------------------------------------------- 主动压缩


@pytest.mark.asyncio
async def test_proactive_compaction_fires_on_measured_prompt_tokens() -> None:
    """阈值看的是**上一次调用的实测 prompt_tokens**，不是自己估算的字符数。

    同样的字符数，中文和英文的 token 能差一倍 —— 估算必然有一边是错的。
    """
    big = Usage(prompt_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS + 5_000, completion_tokens=50)
    rounds: list[_Round] = [
        _tools_round(),  # 第 1 步：攒一点历史
        _tools_round(big),  # 第 2 步：这一步的 prompt_tokens 越线
        _round("text", content="收敛了"),
    ]

    events = await _collect(
        _ScriptedProvider(rounds),
        max_steps=None,
        compact_trigger_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS,
        token_budget=_ROOMY_BUDGET,
        keep_recent_steps=_TIGHT_KEEP,
    )

    compacted = _compactions(events)
    assert compacted, "prompt_tokens 已经越过阈值，应该压一次"
    assert compacted[0].reason == "proactive"


@pytest.mark.asyncio
async def test_no_compaction_when_trigger_is_none() -> None:
    """`compact_trigger_tokens=None` 时一次都不压。

    正常链路都带阈值（agent 循环用实测 `prompt_tokens`），这个组合只剩测试
    与排查在用：把主动压缩关掉，单独验「撞到超窗再压」那条兜底路。
    """
    huge = Usage(prompt_tokens=10_000_000, completion_tokens=50)
    rounds: list[_Round] = [
        _tools_round(),
        _tools_round(huge),
        _round("text", content="好了"),
    ]

    events = await _collect(
        _ScriptedProvider(rounds),
        max_steps=None,
        compact_trigger_tokens=None,
        token_budget=_ROOMY_BUDGET,
        keep_recent_steps=_TIGHT_KEEP,
    )

    assert not _compactions(events)


@pytest.mark.asyncio
async def test_proactive_compaction_shrinks_the_history_sent_upstream() -> None:
    """压完要把新历史交给后续请求 —— 否则压了个寂寞，条数还是那么多。"""
    big = Usage(prompt_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS + 1_000, completion_tokens=50)
    rounds: list[_Round] = [_tools_round(big) for _ in range(8)]
    rounds.append(_round("text", content="好了"))
    provider = _ScriptedProvider(rounds)

    await _collect(
        provider,
        max_steps=None,
        compact_trigger_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS,
        token_budget=_ROOMY_BUDGET,
        keep_recent_steps=_TIGHT_KEEP,
    )

    lengths = [len(call.messages) for call in provider.calls]
    assert max(lengths) > min(lengths), "历史长度必须真的变过，否则压缩没生效"


@pytest.mark.asyncio
async def test_compaction_usage_is_added_to_the_total() -> None:
    """摘要那次调用的 token 也要进总账。

    不计的话 token 预算就是假账：压缩本身能花掉几千 token，藏起来会让
    「怎么预算还有一半但已经停了」变成无法解释的现象。
    """
    big = Usage(prompt_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS + 1_000, completion_tokens=50)
    rounds: list[_Round] = [
        _tools_round(),
        _tools_round(big),
        _tools_round(Usage(prompt_tokens=500, completion_tokens=50)),
        _round("text", content="好了"),
    ]

    events = await _collect(
        _ScriptedProvider(rounds),
        max_steps=None,
        compact_trigger_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS,
        token_budget=_ROOMY_BUDGET,
        keep_recent_steps=_TIGHT_KEEP,
    )

    usages = [event for event in events if isinstance(event, UsageReported)]
    # 压缩那次单独发一帧，`latency_ms == 0` 是它的特征（没有真实往返可计）。
    compaction_frames = [event for event in usages if event.latency_ms == 0]
    assert compaction_frames, "压缩调用必须自己发一帧用量，否则账本对不上"
    assert _finished(events).total_tokens >= sum(event.total_tokens for event in usages)


# --------------------------------------------------------------- 超窗兜底


@pytest.mark.asyncio
async def test_overflow_triggers_compaction_and_retries_the_same_step() -> None:
    """上游报超窗时当场压一次再重试，用户不该看到这一步失败。"""
    rounds: list[_Round] = [
        _tools_round(),
        _tools_round(),
        # 第 3 步：上游说输入太长
        _round("error", error=ContextWindowExceeded("输入超过模型的上下文窗口")),
        # ↑ 之后循环会为了压缩而单独发一次模型调用 —— 那一轮的响应必须是有正文的
        #   文本，否则 `compact_history` 会判定「摘要为空」而失败（那也是一种
        #   合法行为，但会让这条用例测不到「压缩后重试」这个主路径）。
        _round("text", content="早期步骤摘要：用户要求把脚本跑通，已完成两轮工具调用。"),
        # 压缩后重试同一步 → 成功
        _tools_round(),
        _round("text", content="压完继续，做完了"),
    ]

    events = await _collect(
        _ScriptedProvider(rounds),
        max_steps=None,
        compact_trigger_tokens=None,
        token_budget=_ROOMY_BUDGET,
        keep_recent_steps=_TIGHT_KEEP,
    )

    compacted = _compactions(events)
    assert len(compacted) == 1
    assert compacted[0].reason == "overflow"
    assert _finished(events).stop_reason == "final"


@pytest.mark.asyncio
async def test_overflow_is_reraised_when_compaction_cannot_help() -> None:
    """压不动时如实抛出 —— 不吞。

    与主动压缩相反：那边失败时历史仍然合法、下一步可能自己就好；
    这里上游刚刚拒绝了请求，不压就必然再失败一次，吞掉只是让用户白等一个往返。
    """
    rounds: list[_Round] = [
        _round("error", error=ContextWindowExceeded("输入超过模型的上下文窗口")),
    ]

    with pytest.raises(ContextWindowExceeded):
        await _collect(
            _ScriptedProvider(rounds),
            max_steps=None,
            compact_trigger_tokens=None,
            token_budget=_ROOMY_BUDGET,
            keep_recent_steps=_TIGHT_KEEP,
        )


@pytest.mark.asyncio
async def test_overflow_compaction_respects_the_max_compactions_cap() -> None:
    """压缩次数有上限，防止「压完还超 → 再压」把预算烧光。"""
    rounds: list[_Round] = [_round("error", error=ContextWindowExceeded("太长")) for _ in range(10)]

    with pytest.raises(ContextWindowExceeded):
        await _collect(
            _ScriptedProvider(rounds),
            max_steps=None,
            compact_trigger_tokens=None,
            token_budget=_ROOMY_BUDGET,
            keep_recent_steps=_TIGHT_KEEP,
            max_compactions=2,
        )


@pytest.mark.asyncio
async def test_non_overflow_provider_errors_are_not_retried() -> None:
    """普通 provider 错误不走压缩重试 —— 那跟上下文长没关系。

    把 500 当超窗处理会让每次上游抖动都多花一次摘要调用的钱。
    """
    rounds: list[_Round] = [_round("error", error=ProviderError("上游 500"))]

    with pytest.raises(ProviderError, match="上游 500"):
        await _collect(
            _ScriptedProvider(rounds),
            max_steps=None,
            compact_trigger_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS,
            token_budget=_ROOMY_BUDGET,
            keep_recent_steps=_TIGHT_KEEP,
        )


# ------------------------------------------------------------- 失败降级


@pytest.mark.asyncio
async def test_compaction_failure_does_not_break_the_task() -> None:
    """压缩失败（摘要请求本身报错）不能让整个任务失败。

    压缩是优化。优化失败时应该降级继续，而不是把用户干到一半的任务扔掉。
    """
    big = Usage(prompt_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS + 1_000, completion_tokens=50)
    rounds: list[_Round] = [
        _tools_round(),
        _tools_round(big),
        # 下一步之前会发摘要请求 → 让它报错
        _round("error", error=ProviderError("摘要上游挂了")),
        _round("text", content="降级但完成了"),
    ]

    events = await _collect(
        _ScriptedProvider(rounds),
        max_steps=None,
        compact_trigger_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS,
        token_budget=_ROOMY_BUDGET,
        keep_recent_steps=_TIGHT_KEEP,
    )

    finished = _finished(events)
    assert finished.stop_reason == "final"
    assert finished.content == "降级但完成了"


@pytest.mark.asyncio
async def test_compaction_failure_tells_the_model_to_be_brief() -> None:
    """压缩失败后要往历史里塞一句「说简短点」。

    不塞的话模型完全不知道发生了什么，会继续贴长内容、下一步继续被拒 ——
    用户看到的症状是「卡住不动」，而不是「上下文太满了」。
    """
    big = Usage(prompt_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS + 1_000, completion_tokens=50)
    rounds: list[_Round] = [
        _tools_round(),
        _tools_round(big),
        _round("error", error=ProviderError("摘要上游挂了")),
        _round("text", content="好，简短说"),
    ]
    provider = _ScriptedProvider(rounds)

    await _collect(
        provider,
        max_steps=None,
        compact_trigger_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS,
        token_budget=_ROOMY_BUDGET,
        keep_recent_steps=_TIGHT_KEEP,
    )

    last_messages = provider.calls[-1].messages
    hint = [m for m in last_messages if "压缩失败" in str(m.get("content"))]
    assert hint, "没告诉模型上下文压不动了，它不知道要减负"
    assert "简短" in str(hint[0]["content"])


@pytest.mark.asyncio
async def test_compaction_failure_backs_off_before_retrying() -> None:
    """失败后退避几步，不要每一步都发一次注定失败的摘要请求。

    不退避的症状：本来只是「优化没做成」，变成「每一步多花一次调用的钱」。
    """
    big = Usage(prompt_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS + 1_000, completion_tokens=50)
    rounds: list[_Round] = [
        _tools_round(),
        _tools_round(big),
        # 第 3 步之前发摘要请求 → 失败
        _round("error", error=ProviderError("摘要挂了")),
        _tools_round(big),  # 第 3 步本体
        # 第 4、5 步：阈值仍然满足，但应被退避挡住
        _tools_round(big),
        _tools_round(big),
        # 第 6 步：退避到期（3 + 3），这里会再试一次压缩 —— 这次给一段正文让它成功
        _round("text", content="重试的摘要"),
        _tools_round(),
        _round("text", content="完成"),
    ]
    provider = _ScriptedProvider(rounds)

    await _collect(
        provider,
        max_steps=None,
        compact_trigger_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS,
        token_budget=_ROOMY_BUDGET,
        keep_recent_steps=_TIGHT_KEEP,
    )

    # 摘要请求的特征：**不带 tools**（循环的决策轮总会传 tools，哪怕是空列表）。
    summary_positions = [index for index, call in enumerate(provider.calls) if call.tools is None]
    assert len(summary_positions) >= 2, "这条用例要看到「失败后又试了一次」才说明退避在起作用"

    # 退避的意义是「别紧接着重试」，不是「永远不再试」。所以断言相邻两次摘要请求
    # 之间隔着正常决策轮（间隔 >= 2），而不是断言总次数。
    for earlier, later in zip(summary_positions, summary_positions[1:], strict=False):
        assert later - earlier >= 2, f"第 {earlier} / {later} 次调用连着发摘要请求，退避没生效"


@pytest.mark.asyncio
async def test_compacted_event_carries_the_summary_body() -> None:
    """压缩事件必须带摘要正文，不能只带长度。

    只带 `summary_chars` 的话，客户端知道「删了一些」，但拿不到替代物 ——
    下次请求补不回来，模型静默失忆。这条断言钉住的是**数据完整性**，
    不是展示：形状对、字数对、正文缺失，是最容易一路绿灯到生产的组合。
    """
    big = Usage(prompt_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS + 5_000, completion_tokens=50)
    rounds: list[_Round] = [
        _tools_round(),
        _tools_round(big),
        _round("text", content="收敛了"),
    ]

    events = await _collect(
        _ScriptedProvider(rounds),
        max_steps=None,
        compact_trigger_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS,
        token_budget=_ROOMY_BUDGET,
        keep_recent_steps=_TIGHT_KEEP,
    )

    compacted = _compactions(events)
    assert compacted, "应该压了一次"
    event = compacted[0]
    assert event.summary, "摘要正文不能是空串 —— 前端要拿它当被删轮次的替代物"
    assert event.summary_chars == len(event.summary), "长度与正文必须自洽"

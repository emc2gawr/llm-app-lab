"""W7-M3：Agent 循环测试（离线，用 `MockProvider` 预置工具调用序列）。

这套用例只测「错了会静默出错」的四件事，不测覆盖率数字：

1. 最终回答那一轮**没有重新生成**（重新生成会让用户看到两遍答案、多花一次钱，
   而且接口照样返回 200，从外部看不出来）；
2. 第 3 次同参调用**被拦下且没执行**（只测「有拦截」不够，得测 handler 真没被调）；
3. `max_steps` / `token_budget` 触发后**确实补了一轮流式总结**（不补的话用户拿到
   一个没有任何最终回答的对话，状态还是 200）；
4. 回填给上游的 assistant 消息**带着 `tool_calls`**（少这个字段上游直接 400，
   但如果只在真机才踩到，单元测试就白写了）。

预置序列这个模式来自 swarm 的 `tests/mock_client.py`：
`MockOpenAIClient.set_sequential_responses([...])`。我们把它做成了
`MockProvider(tool_call_rounds=...)`，好处是整条链路（provider → FallbackChain →
LLMClient → 循环）都是真代码，只有最外层的 HTTP 被换掉。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any

from lab.agent.loop import (
    REPEAT_HINT,
    AgentEvent,
    AgentFinished,
    TextDelta,
    ToolCallRequested,
    ToolExecuted,
    UsageReported,
    build_assistant_message,
    build_tool_message,
    canonical_arguments,
    run_agent,
)
from lab.agent.tools import ToolRegistry, ToolResult, build_default_registry
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.router import Deployment
from lab.providers.base import LLMRequest, LLMResponse, ToolCall
from lab.providers.mock import MockProvider


def _settings() -> Settings:
    return Settings.model_validate({"LLM_API_KEY": "sk-test"})


class _SpyClient(LLMClient):
    """数一下 `stream()` 被调了几次。

    真实 `LLMClient.stream` 是生成器函数：调用它只造生成器，不发请求。所以
    「有没有调用」可以在调用处计数，不依赖网络。
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.stream_calls = 0

    def stream(self, *args: Any, **kwargs: Any) -> Iterator[str]:
        self.stream_calls += 1
        return super().stream(*args, **kwargs)


def _client(provider: MockProvider) -> _SpyClient:
    return _SpyClient([Deployment(provider, "mock/mock-chat")], settings=_settings())


async def _collect(client: LLMClient, registry: ToolRegistry, **kwargs: Any) -> list[AgentEvent]:
    events: list[AgentEvent] = []
    async for event in run_agent(
        client=client,
        registry=registry,
        messages=[{"role": "user", "content": "对比 2025Q1 与 2026Q1 的核心 CPI"}],
        **kwargs,
    ):
        events.append(event)
    return events


async def test_final_round_reuses_completion_without_restreaming() -> None:
    """模型不再返回 `tool_calls` 的那一轮，答案就在 `content` 里，直接用它。

    如果这里改回「再调一次 `client.stream()`」，用户会看到答案被生成两遍：
    第一遍当成 `TextDelta` 立刻推出去，第二遍又流式推一遍。接口状态码 200、
    日志也正常，只有在真机上盯着屏幕才能发现 —— 所以必须有单元测试钉住。
    """
    final_answer = "2025Q1 与 2026Q1 的核心 CPI 相差 0.6 个百分点。"
    provider = MockProvider(
        settings=_settings(),
        content=final_answer,
        tool_call_rounds=[
            [ToolCall(id="call_1", name="calculate", arguments='{"expression":"310-250"}')]
        ],
    )
    client = _client(provider)

    events = await _collect(client, build_default_registry())

    executed = [event for event in events if isinstance(event, ToolExecuted)]
    assert [event.name for event in executed] == ["calculate"]
    assert executed[0].ok is True
    assert "60" in executed[0].content

    # 关键断言：最终答案只来自决策轮那一次 complete，没有额外流式重算。
    assert [event.text for event in events if isinstance(event, TextDelta)] == [final_answer]
    assert client.stream_calls == 0

    finished = events[-1]
    assert isinstance(finished, AgentFinished)
    assert finished.stop_reason == "final"
    assert finished.content == final_answer
    assert len(finished.steps) == 2
    assert finished.steps[0].is_final is False
    assert finished.steps[1].is_final is True
    # 两轮各记一次用量：`UsageReported` 不能只在流式那条路上发。
    assert len([event for event in events if isinstance(event, UsageReported)]) == 2


async def test_third_identical_call_is_blocked_and_not_executed() -> None:
    """第 1 次执行、第 2 次执行但追加提示、第 3 次拦下不执行。

    为什么第 2 次不能直接拦：实测模型会「原样重试一次」——它以为自己上一轮没调到。
    直接拦下它永远学不到「参数要改」，于是下一轮还是同参，白白烧步数。

    这里显式传 `max_repeats=2`：要验的是「第 `max_repeats + 1` 次拦下」这套计数与
    拦截逻辑，不是生产默认值本身。生产默认已经放宽到 4（任务模式要允许「改完文件
    重跑同一条命令」），让它跟着漂会把一条机制测试变成一条常量测试。
    """
    same_call = ToolCall(id="call_1", name="calculate", arguments='{"expression": "1+1"}')
    provider = MockProvider(
        settings=_settings(),
        content="已算过。",
        tool_call_rounds=[[same_call], [same_call], [same_call]],
    )
    client = _client(provider)

    events = await _collect(client, build_default_registry(), max_repeats=2)

    executed = [event for event in events if isinstance(event, ToolExecuted)]
    assert len(executed) == 3
    assert [event.blocked for event in executed] == [False, False, True]

    # 第 2 次仍执行，但结果里带着提示，模型能读到「别再这么调」。
    assert executed[1].ok is True
    assert REPEAT_HINT in executed[1].content
    assert REPEAT_HINT not in executed[0].content

    # 第 3 次根本没进 handler：返回的是拦截信息，不是工具自己的结果。
    assert executed[2].ok is False
    assert executed[2].blocked is True
    assert "已拦截" in (executed[2].error or "")

    finished = events[-1]
    assert isinstance(finished, AgentFinished)
    assert finished.stop_reason == "final"


async def test_repeat_detection_only_counts_consecutive_calls() -> None:
    """重复检测只数「连续」同参，不是全程累计。

    模型先查 A 再查 B、回头**又查一次同样的 A**，这是正常的取证顺序，
    不是死循环。按全程累计实现的话，它会被当成第 2 次同参而被打上提示
    （再回来一次就被拦下），用户看到的是「明明在正常干活却被系统警告」。
    真正「A、B、A、B」来回震荡由 `max_steps` 兜住，不需要重复检测管。
    """
    first = ToolCall(id="call_a1", name="calculate", arguments='{"expression": "1+1"}')
    other = ToolCall(id="call_b1", name="get_gateway_stats", arguments="{}")
    first_again = ToolCall(id="call_a2", name="calculate", arguments='{"expression":"1+1"}')
    provider = MockProvider(
        settings=_settings(),
        content="已交叉核对。",
        tool_call_rounds=[[first], [other], [first_again]],
    )
    client = _client(provider)

    events = await _collect(client, build_default_registry())

    executed = [event for event in events if isinstance(event, ToolExecuted)]
    assert [event.name for event in executed] == [
        "calculate",
        "get_gateway_stats",
        "calculate",
    ]
    # 第 3 次虽然参数和第 1 次一样（且 JSON 格式不同），但因为中间隔了别的工具，
    # 属于新一轮连续计数：不拦、也不打重复提示。
    assert [event.blocked for event in executed] == [False, False, False]
    assert not any(REPEAT_HINT in event.content for event in executed)


async def test_repeat_hint_survives_failed_tool_result() -> None:
    """第 2 次同参调用如果**失败**，提示必须加进 `error`，不能加进 `content`。

    `ToolResult.to_tool_message()` 在 `ok=False` 时走 `ToolError: {error}` 分支，
    `content` 整个被忽略。如果提示一律往 `content` 里加，模型看到的就只剩
    工具自己的报错，看不到「这是重复调用」，于是它继续原样重试 ——
    提示形同在代码里写了但没生效，而且没有任何测试会发现。
    """
    blocked = ToolCall(id="call_1", name="calculate", arguments='{"expression": "1+"}')
    provider = MockProvider(
        settings=_settings(),
        content="算式不对。",
        tool_call_rounds=[[blocked], [blocked]],
    )
    client = _client(provider)

    events = await _collect(client, build_default_registry())

    executed = [event for event in events if isinstance(event, ToolExecuted)]
    assert len(executed) == 2
    assert [event.ok for event in executed] == [False, False]
    # 第 1 次没有提示；第 2 次两条信息都在，且都在 `to_tool_message()` 取的那个字段上。
    assert REPEAT_HINT not in executed[0].content
    assert "ToolError" in executed[1].content
    assert REPEAT_HINT in executed[1].content


async def test_max_steps_forces_streamed_summary() -> None:
    """跑满步数时必须补一轮「摘掉 tools」的流式总结。

    不补的话 `AgentFinished.content` 是空串，前端拿到一个没有任何回答的助手气泡，
    而 HTTP 状态码是 200 —— 这是最典型的「静默出错」。
    """
    provider = MockProvider(
        settings=_settings(),
        content="未能完成查询",
        tool_call_rounds=[
            [ToolCall(id="call_1", name="calculate", arguments='{"expression":"1+1"}')],
            [ToolCall(id="call_2", name="calculate", arguments='{"expression":"2+2"}')],
        ],
    )
    client = _client(provider)

    events = await _collect(client, build_default_registry(), max_steps=2)

    finished = events[-1]
    assert isinstance(finished, AgentFinished)
    assert finished.stop_reason == "max_steps"
    # 2 个决策轮 + 1 个总结轮
    assert len(finished.steps) == 3
    assert finished.steps[-1].is_final is True
    # 总结轮走的是流式那条路，且文本完整拼起来了。
    assert client.stream_calls == 1
    assert "".join(event.text for event in events if isinstance(event, TextDelta)) == (
        "未能完成查询"
    )
    assert finished.content == "未能完成查询"


async def test_token_budget_stops_before_max_steps() -> None:
    """token 预算比步数先到时就该先停 —— 两条护栏是独立的，不是一条。"""
    provider = MockProvider(
        settings=_settings(),
        content="预算用完",
        tool_call_rounds=[
            [ToolCall(id="call_1", name="calculate", arguments='{"expression":"1+1"}')],
            [ToolCall(id="call_2", name="calculate", arguments='{"expression":"2+2"}')],
        ],
    )
    client = _client(provider)

    # MockProvider 默认 usage 是 5 + 3 = 8 token，预算设 1 一定在第一步之后触发。
    events = await _collect(client, build_default_registry(), max_steps=6, token_budget=1)

    finished = events[-1]
    assert isinstance(finished, AgentFinished)
    assert finished.stop_reason == "token_budget"
    # 只跑了 1 个决策轮就被预算拦下，剩下 5 步没白烧。
    assert len(finished.steps) == 2
    assert client.stream_calls == 1


def test_canonical_arguments_ignores_json_formatting() -> None:
    """重复检测靠规范化后的字符串，不能靠原始 JSON。

    模型每次重新生成的 JSON 空格与键序都可能不同（`{"a":1,"b":2}` 与
    `{"b": 2, "a": 1}`），直接比原文会漏判，同一个无用调用就能无限重复。
    """
    assert canonical_arguments('{"b": 2, "a": 1}') == canonical_arguments('{"a":1,"b":2}')
    assert canonical_arguments({"a": 1, "b": 2}) == canonical_arguments('{"a":1,"b":2}')
    assert canonical_arguments("") == "{}"
    # 坏 JSON 原样返回：工具层会拒掉它，那本身也算一次失败调用。
    assert canonical_arguments("{not json") == "{not json"


def test_build_assistant_message_keeps_tool_calls() -> None:
    """assistant 消息必须原样带回 `tool_calls`，否则上游 400。

    实测报错原文：`An assistant message with 'tool_calls' must be followed by
    tool messages responding to each 'tool_call_id'` —— 上游是靠 assistant 消息里
    这个字段认出「这一轮调过工具」，只回填 `role="tool"` 它认不出来。
    """
    response = LLMResponse(
        content="",
        model="mock-chat",
        provider="mock",
        usage=Usage(prompt_tokens=1, completion_tokens=1),
        tool_calls=[ToolCall(id="call_9", name="calculate", arguments='{"expression":"1+1"}')],
        finish_reason="tool_calls",
    )

    message = build_assistant_message(response)

    assert message["role"] == "assistant"
    assert message["content"] == ""
    assert message["tool_calls"] == [
        {
            "id": "call_9",
            "type": "function",
            "function": {"name": "calculate", "arguments": '{"expression":"1+1"}'},
        }
    ]
    # tool 消息的 content 必须是字符串（上游不接受对象）。
    tool_message = build_tool_message("call_9", ToolResult(ok=False, error="参数不对"))
    assert tool_message == {
        "role": "tool",
        "tool_call_id": "call_9",
        "content": "ToolError: 参数不对",
    }


class _ChattyProvider(MockProvider):
    """工具轮也带一句过渡话：`MockProvider` 这类轮默认 `content=""`。"""

    def complete(self, req: LLMRequest) -> LLMResponse:
        response = super().complete(req)
        if response.tool_calls:
            return replace(response, content="我先算一下。")
        return response


async def test_transition_text_is_streamed_before_the_tool_call() -> None:
    """带工具调用那一轮模型先说的话，必须作为 `TextDelta` 发出去。

    它已经进了历史（`build_assistant_message`），但过去只发工具卡；前端于是看到工具卡
    凭空出现，模型那句「我先算一下」整段消失 —— 历史里有、界面上没有，用户会以为
    模型没说话就动了手。
    """
    provider = _ChattyProvider(
        settings=_settings(),
        content="结论：相差 0.6 个百分点。",
        tool_call_rounds=[
            [ToolCall(id="call_1", name="calculate", arguments='{"expression":"310-250"}')]
        ],
    )

    events = await _collect(_client(provider), build_default_registry())

    texts = [event.text for event in events if isinstance(event, TextDelta)]
    assert texts == ["我先算一下。", "结论：相差 0.6 个百分点。"]
    # 顺序：过渡文本先到、工具卡后到，前端才能渲染成「说一句 → 调工具」。
    streamed = [event for event in events if isinstance(event, (TextDelta, ToolCallRequested))]
    assert [type(event).__name__ for event in streamed[:2]] == ["TextDelta", "ToolCallRequested"]

"""tests/unit/test_compaction.py —— 上下文压缩的单元级测试。

为什么单独一个文件：压缩这块的失败模式全是**静默**的。
压错了不会报错，只表现为「模型突然忘了用户在做什么」或「上游 400」；
压得太勤不会报错，只表现为「任务变得很贵而且慢」。所以要把几个
「错了也看不出来」的性质钉住：

1. **工具消息不能和它的 tool_calls 分家** —— 拆开上游直接 400，
   而且只在历史长到需要压的时候才会踩到（本地短对话永远测不出来）。
2. **system 提示永远不被摘要、也不被裁** —— 丢了它模型就不知道自己是 agent。
3. **摘要消息用 `role=user`** —— 用 assistant 会让模型把摘要当成自己的原话，
   之后引用「我之前说过……」时说的其实是摘要器写的话。
4. **压缩失败时历史保持原样** —— 半改半不改的历史比不改更糟。
"""

from __future__ import annotations

from typing import Any

import pytest

from lab.agent.compaction import (
    DEFAULT_CHAT_CONTEXT_TOKENS,
    DEFAULT_COMPACT_TRIGGER_TOKENS,
    DEFAULT_KEEP_RECENT_STEPS,
    DEFAULT_MAX_COMPACTIONS,
    Compacted,
    build_summary_prompt,
    compact_history,
    estimate_message_tokens,
    estimate_messages_tokens,
    needs_compaction,
    render_unit,
    split_units,
)
from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import ProviderError
from lab.core.router import Deployment
from lab.providers.mock import MockProvider


def _settings() -> Settings:
    return Settings.model_validate({"LLM_API_KEY": "sk-test"})


def _offline(content: str, usage: Usage | None = None) -> MockProvider:
    """构造一个**永久离线**的 MockProvider。

    `MockProvider` 默认会走父类的模板方法、真发 HTTP 到 `mock.local` ——
    单测里那就是真的去解析域名。传一个只含空列表的 `tool_call_rounds`
    会把它切进「脚本模式」：每轮取出空调用列表 → 直接返回 `content`，
    一个包都不用发。这是让这个文件真正脱网的关键。
    """
    return MockProvider(_settings(), content=content, usage=usage, tool_call_rounds=[[]])


def _client(provider: MockProvider) -> LLMClient:
    return LLMClient([Deployment(provider, "mock/mock-chat")], settings=_settings())


def _assistant_call(name: str = "read_file", args: str = '{"path":"a.py"}') -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": name, "arguments": args},
            }
        ],
    }


def _tool(content: str = "文件内容") -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": "call-1", "content": content}


# --------------------------------------------------------------- 单元切分


def test_split_units_keeps_tool_messages_with_their_calls() -> None:
    """工具结果必须和发起它的 assistant 消息待在同一个单元里。

    拆开的后果是上游 400：`messages with role 'tool' must be a response to a
    preceding message with 'tool_calls'`。这个约束不是「最好这样」，是硬的。
    """
    messages = [
        {"role": "system", "content": "你是助手"},
        {"role": "user", "content": "读一下 a.py"},
        _assistant_call(),
        _tool("print(1)"),
        {"role": "assistant", "content": "读到了"},
    ]
    units = split_units(messages)

    assert len(units) == 4
    assert units[0] == [messages[0]]
    assert units[1] == [messages[1]]
    # 关键：assistant + tool 是一个单元，不可拆
    assert units[2] == [messages[2], messages[3]]
    assert units[3] == [messages[4]]


def test_split_units_handles_parallel_tool_calls() -> None:
    """一次发起多个工具调用时，它们的结果都归到同一个单元。

    模型经常一轮读三个文件（并行 tool_calls），结果三条 tool 消息连着回来。
    漏掉任何一条都等于留下一个孤立的 tool 消息。
    """
    messages = [
        _assistant_call(),
        _tool("a"),
        _tool("b"),
        _tool("c"),
    ]
    units = split_units(messages)
    assert len(units) == 1
    assert len(units[0]) == 4


def test_split_units_separates_independent_tool_messages() -> None:
    """没有前置 assistant 的 tool 消息自己成单元（不该发生，但也不能崩）。"""
    units = split_units([_tool("孤儿"), {"role": "user", "content": "继续"}])
    assert len(units) == 2


# ------------------------------------------------------------------ 阈值


@pytest.mark.parametrize(
    ("prompt_tokens", "trigger", "expected"),
    [
        (0, 48_000, False),
        (47_999, 48_000, False),
        (48_000, 48_000, True),
        (100_000, 48_000, True),
        # None / 0 / 负数 = 永不主动压（只留超窗兜底那条路）
        (10_000_000, None, False),
        (10_000_000, 0, False),
        (10_000_000, -1, False),
    ],
)
def test_needs_compaction(prompt_tokens: int, trigger: int | None, expected: bool) -> None:
    """阈值判断本身要精确到边界 —— 差一就在这里，差一万步在真机上。"""
    assert needs_compaction(prompt_tokens, trigger) is expected


# ------------------------------------------------------------------ 渲染


def test_render_unit_labels_every_role() -> None:
    """摘要器看到的是一段纯文本，每种消息都要有标签，否则分不清谁说的。"""
    unit = [
        {"role": "assistant", "content": "我先看看", "tool_calls": None},
        _assistant_call("run_code", '{"code":"print(1)"}'),
        _tool("退出码：0"),
    ]
    # 第一个是普通 assistant（无 tool_calls），单独渲染
    rendered = render_unit(unit)
    assert "[助手] 我先看看" in rendered
    assert "[调用 run_code]" in rendered
    assert "[工具结果] 退出码：0" in rendered


def test_render_unit_clips_long_tool_results_but_keeps_the_tail() -> None:
    """工具结果超长时要裁，但必须留尾巴 —— 报错信息在最末尾。

    只留头的话，摘要器永远看不到 `NameError: name 'x' is not defined`，
    于是摘要里写「脚本运行失败」却不写失败在哪，下一轮还得重新踩一遍。
    """
    tail_marker = "NameError: name 'buckets' is not defined"
    content = ("x" * 5_000) + tail_marker
    rendered = render_unit([_tool(content)])

    assert len(rendered) < len(content)
    assert tail_marker in rendered, "末尾的报错被裁掉了，摘要就白写了"
    assert "省略" in rendered


def test_build_summary_prompt_has_the_task_and_the_tail() -> None:
    """摘要请求本身也可能超窗，超了要硬截 —— 但任务要求和最近进展必须留。"""
    units = [
        [{"role": "user", "content": "把 report.py 修好"}],
        [{"role": "assistant", "content": "好" * 100_000}],
        [{"role": "assistant", "content": "最后一步"}],
    ]
    prompt = build_summary_prompt(units)
    assert "把 report.py 修好" in prompt
    assert "最后一步" in prompt
    assert "省略" in prompt


# ------------------------------------------------------- compact_history


def test_compact_history_returns_none_when_nothing_to_compress() -> None:
    """历史太短时压了也白压 —— 返回 None，调用方按「本次不用压」处理。

    静默返回空历史才是灾难：调用方会以为压成功，然后拿一份没有 system 的
    历史继续跑。
    """
    messages = [{"role": "user", "content": "在吗"}]
    client = _client(_offline("不该被调用"))
    assert compact_history(messages, client=client) is None


def test_compact_history_keeps_system_prompt_out_of_the_summary() -> None:
    """system 提示永不被摘要、永不被裁。

    丢了它，模型就不知道自己是个会调工具的 agent —— 症状是「突然开始
    用纯文本假装调用工具」，或者干脆不调了。这个错必须由结构保证。
    """
    system = {"role": "system", "content": "你是任务模式 agent，必须用工具"}
    messages: list[dict[str, Any]] = [system]
    for index in range(6):
        messages.append({"role": "user", "content": f"第 {index} 步"})
        messages.append({"role": "assistant", "content": f"好了 {index}"})

    client = _client(_offline("早期步骤摘要"))
    result = compact_history(messages, client=client, keep_recent=2)

    assert result is not None
    assert result.messages[0] == system, "system 必须原样在第 0 条"
    assert result.messages[0]["content"] == "你是任务模式 agent，必须用工具"


def test_compact_history_injects_summary_as_user_role() -> None:
    """摘要注入成 `role=user`，不是 assistant。

    用 assistant 的话，模型会把这当成自己说过的话 —— 用户问「你刚才说
    什么」，它复述的是摘要器写的文字。用 user 则清楚是「背景材料」。
    """
    messages: list[dict[str, Any]] = [{"role": "user", "content": "开始"}]
    for index in range(6):
        messages.append({"role": "assistant", "content": f"步骤 {index}"})

    client = _client(_offline("这是摘要正文"))
    result = compact_history(messages, client=client, keep_recent=2)

    assert result is not None
    # 按内容找，不写死索引：有 system 时摘要在第 1 条，没有时在第 0 条。
    summary_message = next(m for m in result.messages if "这是摘要正文" in str(m.get("content")))
    assert summary_message["role"] == "user"
    # 前缀要说明「原始消息被移除了」，否则模型以为历史天然就长这样
    assert "摘要" in summary_message["content"]


def test_compact_history_keeps_the_recent_tail_verbatim() -> None:
    """最近的几步必须一字不改地留着 —— 那是模型当前最需要的上下文。"""
    messages: list[dict[str, Any]] = [{"role": "user", "content": "开始"}]
    for index in range(6):
        messages.append({"role": "assistant", "content": f"步骤 {index}"})

    client = _client(_offline("摘要"))
    result = compact_history(messages, client=client, keep_recent=2)

    assert result is not None
    assert result.kept == 2
    assert result.messages[-1]["content"] == "步骤 5"
    assert result.messages[-2]["content"] == "步骤 4"


def test_compact_history_counts_dropped_messages() -> None:
    """`dropped` / `kept` 是消息条数：前端显示「丢了 N 条」要用它。"""
    messages: list[dict[str, Any]] = []
    for _ in range(10):
        messages.append(_assistant_call())
        messages.append(_tool())

    client = _client(_offline("摘要"))
    result = compact_history(messages, client=client, keep_recent=2)

    assert result is not None
    assert result.kept == 4  # 2 个单元 × 2 条
    assert result.dropped == 16


def test_compact_history_preserves_tool_call_pairing() -> None:
    """压完之后每一对 assistant-tool 仍然相连（这是最容易写错的一条）。"""
    messages: list[dict[str, Any]] = []
    for index in range(6):
        messages.append(_assistant_call(name=f"tool_{index}"))
        messages.append(_tool(f"结果 {index}"))

    client = _client(_offline("摘要"))
    result = compact_history(messages, client=client, keep_recent=2)

    assert result is not None
    # 逐条检查：每个 role=tool 的前一条必须是带 tool_calls 的 assistant
    for index, message in enumerate(result.messages):
        if message.get("role") != "tool":
            continue
        assert index > 0
        previous = result.messages[index - 1]
        assert previous.get("role") == "assistant"
        assert previous.get("tool_calls"), "出现了孤立的 tool 消息，上游会 400"


def test_compact_history_reports_summary_usage() -> None:
    """摘要那次调用的 token 也要报出来 —— 不做的话 token 预算就是假账。"""
    messages: list[dict[str, Any]] = [{"role": "user", "content": "开始"}]
    for index in range(6):
        messages.append({"role": "assistant", "content": f"步骤 {index}"})

    provider = _offline("摘要", usage=Usage(prompt_tokens=1_200, completion_tokens=80))
    client = _client(provider)
    result = compact_history(messages, client=client, keep_recent=2)

    assert result is not None
    assert result.usage is not None
    assert result.usage.prompt_tokens == 1_200
    assert result.usage.completion_tokens == 80


def test_compact_history_raises_on_empty_summary() -> None:
    """摘要为空时要抛，不能静默返回「压缩成功但什么都没省」。

    静默的后果：调用方以为压过了，继续带着满窗历史发请求，下一次照样 400 ——
    而且再也找不到「为什么压缩没生效」的原因。
    """
    messages: list[dict[str, Any]] = [{"role": "user", "content": "开始"}]
    for index in range(6):
        messages.append({"role": "assistant", "content": f"步骤 {index}"})

    client = _client(_offline("   "))
    with pytest.raises(ValueError, match="空内容"):
        compact_history(messages, client=client, keep_recent=2)


def test_compact_history_propagates_provider_errors() -> None:
    """上游挂了要把异常抛出去，让调用方决定降级方式。

    在这里吞掉的话，「压缩失败」和「不需要压缩」在调用方看起来一模一样。
    """
    messages: list[dict[str, Any]] = [{"role": "user", "content": "开始"}]
    for index in range(6):
        messages.append({"role": "assistant", "content": f"步骤 {index}"})

    client = _client(
        MockProvider(_settings(), error=ProviderError("上游 500"), tool_call_rounds=[[]])
    )
    with pytest.raises(ProviderError):
        compact_history(messages, client=client, keep_recent=2)


def test_compacted_is_frozen_and_carries_the_new_history() -> None:
    """返回值是不可变记录，且 `messages` 就是可以直接替换进循环的新历史。"""
    messages: list[dict[str, Any]] = [{"role": "user", "content": "开始"}]
    for index in range(6):
        messages.append({"role": "assistant", "content": f"步骤 {index}"})

    client = _client(_offline("摘要"))
    result = compact_history(messages, client=client, keep_recent=2)

    assert isinstance(result, Compacted)
    assert len(result.messages) < len(messages)
    with pytest.raises(AttributeError):
        result.dropped = 0  # type: ignore[misc]


def test_default_keep_recent_is_small_enough_to_actually_compress() -> None:
    """默认保留步数不能太大，否则长对话永远压不动（每步都在保留区里）。"""
    assert 1 <= DEFAULT_KEEP_RECENT_STEPS <= 5


def test_compact_history_sends_a_prompt_that_names_the_task() -> None:
    """发给摘要器的提示里必须带着原始任务，否则摘要会变成一份无主的日志。"""
    captured: list[list[dict[str, Any]]] = []

    class _RecordingProvider(MockProvider):
        def complete(self, req: Any) -> Any:
            captured.append(list(req.messages))
            return super().complete(req)

    messages: list[dict[str, Any]] = [{"role": "user", "content": "把 report.py 修好并跑通"}]
    for index in range(6):
        messages.append({"role": "assistant", "content": f"步骤 {index}"})

    client = _client(_RecordingProvider(_settings(), content="摘要", tool_call_rounds=[[]]))
    compact_history(messages, client=client, keep_recent=2)

    assert captured, "摘要请求根本没发出去"
    prompt = captured[0][0]["content"]
    assert "把 report.py 修好并跑通" in prompt
    assert "记录开始" in prompt and "记录结束" in prompt


# ---- 估算（对话档 256k 那条阈值靠它） ----


def test_estimate_counts_cjk_by_character() -> None:
    """中文一字一 token —— 这是估算器赖以工作的基本假设。"""
    assert estimate_message_tokens({"role": "user", "content": "你好"}) == 2 + 4
    assert estimate_message_tokens({"role": "user", "content": ""}) == 4, "空正文只剩固定开销"


def test_estimate_counts_tool_call_arguments() -> None:
    """工具调用的参数必须计入。

    `write_file` 与 `run_code` 的 arguments 里可能是整份文件或一整段代码，
    漏掉它会让估算在任务型对话上偏掉一个数量级 —— 而这条偏差只在真机上
    表现为「明明快到窗口了却一直不压」。
    """
    plain = estimate_message_tokens({"role": "assistant", "content": ""})
    loaded = estimate_message_tokens(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": '{"path": "a.py", "content": "' + "写" * 500 + '"}',
                    },
                }
            ],
        }
    )
    assert loaded > plain + 500


def test_estimate_sums_the_whole_array() -> None:
    """整段估算就是逐条相加 —— 不做任何取整或平均。"""
    messages = [
        {"role": "user", "content": "一二三"},
        {"role": "assistant", "content": "四五"},
    ]
    assert estimate_messages_tokens(messages) == sum(
        estimate_message_tokens(message) for message in messages
    )
    assert estimate_messages_tokens([]) == 0


def test_chat_context_budget_is_256k() -> None:
    """对话档的上下文政策上限是 256k —— 用户明确要求的那个数。"""
    assert DEFAULT_CHAT_CONTEXT_TOKENS == 256_000


def test_max_compactions_covers_a_full_legal_run() -> None:
    """压缩上限必须容得下「一整个合法任务」，同时仍是一道刹车。

    默认配方是不限步数 + 100 万 token 预算 + 4.8 万触发。每压一次
    `last_prompt_tokens` 会归零，所以要再攒够 4.8 万才可能压第二次 ——
    一次合法任务的压缩次数上界大约是 `1_000_000 / 48_000 ≈ 21`。

    这个上限原来写的是 8。它的问题不是「防烧钱」这个理由不对，而是 8 比
    合法任务需要的次数还小：跑到第 9 次压缩时 `run_agent` 会在超窗兜底那支
    直接 raise，症状是「跑得好好的长任务突然 400」，而中间那些摘要请求
    已经花掉的钱一分也拿不回来。
    """
    # 在里面 import：`lab.agent.loop` 反过来 import `compaction`，
    # 模块顶层互相引用在某些导入顺序下会打转。
    from lab.agent.loop import DEFAULT_TOKEN_BUDGET

    legal = DEFAULT_TOKEN_BUDGET // DEFAULT_COMPACT_TRIGGER_TOKENS
    assert DEFAULT_MAX_COMPACTIONS > legal
    assert DEFAULT_MAX_COMPACTIONS <= legal * 2

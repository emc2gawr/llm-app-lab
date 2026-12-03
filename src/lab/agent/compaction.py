"""任务模式的上下文压缩：把早期对话段换成摘要、保留最近几步原文；触发只看实测
`usage.prompt_tokens`；切分最小单位是「单元」（带 `tool_calls` 的 assistant + 其全部
`role=tool` 结果），只在单元边界裁剪，否则孤立 tool 消息会被上游 400 拒绝。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

from lab.core.client import LLMClient
from lab.core.cost import Usage
from lab.core.tokens import (
    CONTEXT_DIGIT_CHARS_PER_TOKEN,
    CONTEXT_PUNCT_TOKENS_EACH,
    estimate_tokens,
)
from lab.providers.base import LLMResponse

#: 上一次调用的 `prompt_tokens` 超过它就压缩。48k 是「多数模型还装得下、但已经该担心」的位置；
#: 它只决定提前压还是撞了再压：小窗口模型会先撞 `ContextWindowExceeded`，走兜底那条路。
DEFAULT_COMPACT_TRIGGER_TOKENS: Final[int] = 48_000

#: 压缩时保留最近几步的原文（按步保留：一步可能吃掉半个窗口，按比例会把尾部裁光）。
DEFAULT_KEEP_RECENT_STEPS: Final[int] = 3

#: 一轮对话最多压缩几次，挡住「压完还超 → 再压」的病态循环，而不是限制正常任务。
#: 默认配方（100 万预算 / 4.8 万触发）合法地需要 ≈ 1_000_000/48_000 ≈ 21 次，24 是取整留余量。
#: 可经 `ChatCompletionRequest.max_compactions` 覆盖（评测要「强制 2 次就停」时不必改常量）。
DEFAULT_MAX_COMPACTIONS: Final[int] = 24
#: 对话模式（`/v1/chat/completions`）压缩时保留最近几条消息。对话模式没有「步」，每个单元
#: 就是一条消息，沿用 3 会只留最近 3 条 —— 一次问答后就什么都不剩，模型连问题都不知道了。
DEFAULT_CHAT_KEEP_RECENT_MESSAGES: Final[int] = 8

#: 对话档的上下文预算。服务端不留状态、手里没有实测 `prompt_tokens`，所以这是**政策**上限：
#: 估算值到 256k 就先压一轮，不等上游拒绝。定小了白压，定大了每轮顶到窗口边缘；真装不下时
#: `ContextWindowExceeded` 仍是兜底。
DEFAULT_CHAT_CONTEXT_TOKENS: Final[int] = 256_000

#: 每条消息除正文外的固定开销（role 标记、分隔符），4 是 OpenAI 格式的经验值。
_MESSAGE_OVERHEAD_TOKENS: Final[int] = 4

#: 摘要本身的输出上限（token）：提示词要求 ≤4000 字，中文按约 1 字 1 token 留余量。
SUMMARY_MAX_TOKENS: Final[int] = 6_000

#: 摘要正文超过这个字符数就截断（防模型不听话写一大篇）。
SUMMARY_MAX_CHARS: Final[int] = 6_000

#: 送给摘要器的工具结果最多保留多少字符：摘要只要能看出「干了什么、结果如何」，完整内容
#: 正是要丢掉的。报错通常在末尾，`_clip` 会留尾巴。
_RENDER_TOOL_CHARS: Final[int] = 500

#: 整段待摘要文本的上限；超了就先按字符硬截（否则摘要请求自己就超窗了）。
_RENDER_TOTAL_CHARS: Final[int] = 60_000

_SUMMARY_PROMPT: Final[str] = (
    "下面是一次多步任务的早期记录（模型与工具的交互）。请把它压缩成一段简短的中文摘要，"
    "供你之后继续同一个任务时参考。\n"
    "必须保留：\n"
    "1. 用户最初的要求（原话要点）；\n"
    "2. 已经确认的事实、数字、文件名、路径、函数名；\n"
    "3. 已经做了哪些改动、结果如何（成功还是失败）；\n"
    "4. 试过但不行的做法（避免之后重复踩坑）；\n"
    "5. 还没解决的问题、下一步打算做什么；\n"
    "6. 记录里如果有待办清单（todo_write 的结果），把还没完成的项原样抄下来。\n"
    "不要保留：完整的文件内容、完整的工具输出、重复的尝试过程、任何客套话。\n"
    "直接给出摘要正文，不要写「好的」「以下是摘要」这类开场白，控制在 4000 字以内。\n"
    "\n"
    "===== 记录开始 =====\n"
)

_SUMMARY_TAIL: Final[str] = "\n===== 记录结束 =====\n"


@dataclass(frozen=True)
class Compacted:
    """一次压缩的结果。

    `usage`/`cost_usd` 是**摘要那次模型调用**的用量，必须计入总账，否则 token 预算就是假账。
    """

    messages: list[dict[str, Any]]
    dropped: int
    kept: int
    summary: str
    usage: Usage | None = None
    cost_usd: float = 0.0
    #: 摘要调用用的模型（记账要写对是哪家）。
    model: str = ""
    provider: str = ""


def needs_compaction(prompt_tokens: int, trigger_tokens: int | None) -> bool:
    """这一次调用之前要不要压缩。`trigger_tokens` 为 `None`/`<=0` 时关掉主动压缩，
    只保留「撞到超窗错误再压」那条路（测试与排查用它单独验兜底）。"""
    if trigger_tokens is None or trigger_tokens <= 0:
        return False
    return prompt_tokens >= trigger_tokens


def estimate_message_tokens(message: dict[str, Any]) -> int:
    """估算一条消息占多少 token（正文 + 工具调用的名字与参数 + 固定开销）。

    用上下文口径（标点、数字各按 2:1 折算）而不是切片器的默认口径：上下文里多是工具返回的
    JSON 和代码，默认口径在 JSON 上少算约四成 —— 那是偏乐观方向，会漏压并直接撞超窗。
    **不动 `lab.core.tokens` 的默认值**：切片边界与已入库向量、评测基线绑在一起。
    """
    total = _MESSAGE_OVERHEAD_TOKENS
    total += estimate_tokens(
        _as_text(message.get("content")),
        punct_tokens_each=CONTEXT_PUNCT_TOKENS_EACH,
        digit_chars_per_token=CONTEXT_DIGIT_CHARS_PER_TOKEN,
    )
    for call in message.get("tool_calls") or ():
        function = (call or {}).get("function") or {}
        total += estimate_tokens(
            _as_text(function.get("name")),
            punct_tokens_each=CONTEXT_PUNCT_TOKENS_EACH,
            digit_chars_per_token=CONTEXT_DIGIT_CHARS_PER_TOKEN,
        )
        total += estimate_tokens(
            _as_text(function.get("arguments")),
            punct_tokens_each=CONTEXT_PUNCT_TOKENS_EACH,
            digit_chars_per_token=CONTEXT_DIGIT_CHARS_PER_TOKEN,
        )
    return total


def estimate_messages_tokens(messages: Iterable[dict[str, Any]]) -> int:
    """估算一整个 `messages` 数组的 token 数。

    误差随文本形态摆得很开，拿它比 `DEFAULT_CHAT_CONTEXT_TOKENS` 是**政策**判断不是硬保证；
    估低了由 `ContextWindowExceeded` 兜底，只多付一个失败的往返。
    """
    return sum(estimate_message_tokens(message) for message in messages)


def split_units(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """把历史切成不可再分的单元：一条 assistant 消息 + 紧跟其后的所有 `role=tool` 消息。

    单元边界是消息序列里唯一合法的裁剪点：只裁 tool 或只裁 assistant 都会留下非法消息，
    上游直接 400。这不是「尽量成对」的启发式，而是结构上的约束。
    """
    units: list[list[dict[str, Any]]] = []
    for message in messages:
        role = message.get("role")
        if role == "tool" and units and _is_tool_carrier(units[-1]):
            units[-1].append(message)
        else:
            units.append([message])
    return units


def _is_tool_carrier(unit: list[dict[str, Any]]) -> bool:
    """这个单元是不是「一个带 tool_calls 的 assistant + 它的结果」。

    看**开头**那条而不是 `unit[-1]`：并行 tool_calls 会连着回来多条 role=tool，判末尾会把
    它们各自拆成单元、留下孤立 tool 消息（上游 400）。这个 bug 只在并行调用时出现。
    """
    if not unit:
        return False
    first = unit[0]
    return first.get("role") == "assistant" and bool(first.get("tool_calls"))


def render_unit(unit: list[dict[str, Any]]) -> str:
    """把一个单元渲染成给摘要器看的纯文本；工具结果只留头尾，完整内容正是要丢掉的东西。"""
    lines: list[str] = []
    for message in unit:
        role = message.get("role")
        if role == "assistant":
            calls = message.get("tool_calls") or []
            content = _as_text(message.get("content"))
            if content.strip():
                lines.append(f"[助手] {content.strip()}")
            for call in calls:
                function = (call or {}).get("function") or {}
                name = function.get("name") or "?"
                arguments = _as_text(function.get("arguments"))
                lines.append(f"[调用 {name}] {_clip(arguments, _RENDER_TOOL_CHARS)}")
        elif role == "tool":
            body = _as_text(message.get("content"))
            lines.append(f"[工具结果] {_clip(body, _RENDER_TOOL_CHARS)}")
        elif role == "user":
            body = _as_text(message.get("content"))
            lines.append(f"[用户] {_clip(body, 2_000)}")
        else:
            body = _as_text(message.get("content"))
            lines.append(f"[{role}] {_clip(body, 500)}")
    return "\n".join(lines)


def _clip(text: str, limit: int) -> str:
    """超长时留头留尾 —— 报错信息通常在最末尾，只截头会把它切掉。"""
    stripped = text.strip()
    if len(stripped) <= limit:
        return stripped
    head = limit * 2 // 3
    tail = limit - head
    omitted = len(stripped) - head - tail
    return f"{stripped[:head]}\n…（省略 {omitted} 字）…\n{stripped[-tail:]}"


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


# 摘要消息的注入前缀。抽成常量是因为任务循环与对话模式两处共用；各写一份必然漏改，
# 而漏掉的那处会让模型把摘要当成用户的新指令。文案要说清：这是什么、原文去哪了、接下来做什么。
_SUMMARY_PREFIX: Final[str] = (
    "（以下是这次任务早期步骤的摘要。原始消息因为太长已经从上下文里移除，"
    "但任务本身还在继续 —— 请基于这份摘要和后面保留的原文继续工作。）"
)


def summary_message(summary: str) -> dict[str, Any]:
    """把一段摘要包成可以塞进 `messages` 的消息。

    用 `role="user"` 而不是 `assistant`：后者会污染模型对自己历史的认知 —— 它会把摘要里的
    结论当成自己的原话，还会以为自己做过摘要器归纳的事。
    """
    return {"role": "user", "content": f"{_SUMMARY_PREFIX}\n\n{summary}"}


def inject_context_summary(
    messages: list[dict[str, Any]], summary: str | None
) -> list[dict[str, Any]]:
    """把客户端带回来的摘要插进历史（system 之后、正文之前）；纯函数，返回新列表。

    压缩只发生在我们这一侧的历史副本里，客户端若丢掉被覆盖的轮次却不带回摘要，模型会静默
    失忆：不报错，只是「忘了前面说的」。插在 system 之后，避免任务摘要覆盖人设。
    """
    if not summary:
        return messages
    index = 0
    while index < len(messages) and messages[index].get("role") == "system":
        index += 1
    return [*messages[:index], summary_message(summary), *messages[index:]]


def build_summary_prompt(units: list[list[dict[str, Any]]]) -> str:
    """把待压缩的单元拼成一次摘要请求的正文。"""
    rendered = "\n\n".join(render_unit(unit) for unit in units)
    if len(rendered) > _RENDER_TOTAL_CHARS:
        # 连摘要请求本身都会超窗时只能硬截：保留开头（任务要求在这里）与结尾（最近的进展），
        # 中间细节丢掉，至少摘要还知道任务是什么、卡在哪。
        head = _RENDER_TOTAL_CHARS * 2 // 3
        tail = _RENDER_TOTAL_CHARS - head
        rendered = (
            f"{rendered[:head]}\n…（中间省略 {len(rendered) - head - tail} 字）…\n"
            f"{rendered[-tail:]}"
        )
    return f"{_SUMMARY_PROMPT}{rendered}{_SUMMARY_TAIL}"


def compact_history(
    messages: list[dict[str, Any]],
    *,
    client: LLMClient,
    model: str | None = None,
    keep_recent: int = DEFAULT_KEEP_RECENT_STEPS,
) -> Compacted | None:
    """同步压缩历史，返回新的完整历史（调用方整体替换）；`None` 表示没什么可压。

    **阻塞**调用（`client.complete` 同步），必须从 `asyncio.to_thread` 进来。**不吞异常**：
    摘要空串说明上游出了问题，静默不改会让循环带着满窗历史继续发，下一次照样 400。
    """
    keep = max(1, keep_recent)
    units = split_units(messages)
    # system 单元永远不进摘要、也不会被裁掉。
    system_unit: list[dict[str, Any]] = []
    if units and units[0] and units[0][0].get("role") == "system":
        system_unit = units.pop(0)

    # 至少要有 1 个单元进摘要，否则这次压缩没有意义。
    if len(units) <= keep:
        return None
    head = units[:-keep]
    tail = units[-keep:]

    prompt = build_summary_prompt(head)
    response: LLMResponse = client.complete(
        [{"role": "user", "content": prompt}],
        temperature=0.0,
        max_tokens=SUMMARY_MAX_TOKENS,
        model=model,
    )
    summary = (response.content or "").strip()
    if not summary:
        raise ValueError("摘要返回了空内容（上游可能拒绝或只给了 tool_calls）")
    if len(summary) > SUMMARY_MAX_CHARS:
        summary = summary[:SUMMARY_MAX_CHARS] + "…"

    compacted_messages: list[dict[str, Any]] = [*system_unit]
    compacted_messages.append(summary_message(summary))
    for unit in tail:
        compacted_messages.extend(unit)

    return Compacted(
        messages=compacted_messages,
        dropped=sum(len(unit) for unit in head),
        kept=sum(len(unit) for unit in tail),
        summary=summary,
        usage=response.usage,
        cost_usd=response.cost_usd,
        model=response.model,
        provider=response.provider,
    )


__all__ = [
    "DEFAULT_CHAT_CONTEXT_TOKENS",
    "DEFAULT_CHAT_KEEP_RECENT_MESSAGES",
    "DEFAULT_COMPACT_TRIGGER_TOKENS",
    "DEFAULT_KEEP_RECENT_STEPS",
    "DEFAULT_MAX_COMPACTIONS",
    "Compacted",
    "build_summary_prompt",
    "compact_history",
    "estimate_message_tokens",
    "estimate_messages_tokens",
    "inject_context_summary",
    "needs_compaction",
    "render_unit",
    "split_units",
    "summary_message",
]

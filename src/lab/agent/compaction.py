"""任务模式的上下文压缩：把早期的对话段换成一段摘要。

## 为什么需要它

问一句答一句的对话几步就结束，历史怎么长都撑不满窗口。但
「写代码 → 跑 → 读报错 → 改 → 再跑」可以跑几十步，而**每一步都要把完整历史
重发一遍**。到某个点必然超过模型的上下文窗口，上游直接 400。

两条路：把历史整段丢掉（模型就忘了用户在做什么），或者压短（保留结论、丢细节）。
这里做后者。

## 和 DSH 的差别（有意简化的部分）

DSH 的 `dsh-compaction-basic` 按「上下文窗口 × 0.8 − 预留」算阈值，按 token
比例保留尾部，并且为了让 KV cache 命中而重放系统提示。这里的简化：

1. **触发看实测值，不看推算值**：直接用上一次调用真实的 `usage.prompt_tokens`。
   不维护「每个模型窗口多大」的表（那张表永远缺一个模型），也不猜。
2. **按步保留，不按比例**：保留最近 `KEEP_RECENT_STEPS` 步原文。比例法在
   「一步就吃掉半个窗口」（读了个大文件）时会把尾部也压到几乎为零，
   而那恰恰是模型当前最需要看的上下文。
3. **不优化缓存**：摘要请求直接发，不重放系统提示去蹭 KV cache 前缀。
   省下一整套跨厂商的前缀对齐逻辑，代价只是压缩那一次调用多花一点钱。
4. **不做单独的「大工具结果剪枝」**：`run_code` / `read_file` 的输出在工具层
   已经裁剪过（`sandbox.MAX_OUTPUT_CHARS` / `file_tools.MAX_READ_LINES`），
   再加一层只会让「模型看到的」和「日志里记的」不一致。

## 一个不能错的约束：工具消息不能和它的 tool_calls 分家

`role=tool` 的消息必须紧跟带 `tool_calls` 的 assistant 消息，否则上游直接 400
（报错原文：`messages with role 'tool' must be a response to a preceding message
with 'tool_calls'`）。所以切分的最小单位不是「一条消息」，而是**一个单元**：
一条 assistant 消息 + 它全部的 tool 结果。压缩只在单元边界上切 ——
这样裁出来的尾巴自己就是合法的，不需要再补任何配对逻辑。
"""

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

#: 上一次调用的 `prompt_tokens` 超过它就压缩。
#:
#: 48k 是「绝大多数模型还装得下、但已经该担心了」的位置：DeepSeek 是 64k，
#: 本地 LM Studio 的模型常在 8k–32k（那种情况会先撞上超窗错误，走另一条路）。
#: 这个值只决定「提前压」还是「撞了再压」，不决定正确性 —— 所以不必很精确。
DEFAULT_COMPACT_TRIGGER_TOKENS: Final[int] = 48_000

#: 压缩时保留最近几步的原文。
DEFAULT_KEEP_RECENT_STEPS: Final[int] = 3

#: 一轮对话最多压缩几次。防止「压完还是超 → 再压 → 还是超」把预算烧光。
#:
#: ## 为什么是 24 而不是 8
#:
#: 这个上限存在的意义是**挡住病态循环**（压完仍然超 → 再压 → 仍然超），
#: 不是「限制正常任务能压几次」。8 的问题是它会在正常任务上先撞到：
#: 默认配方是「不限步数 + 100 万 token 预算 + 4.8 万触发」，压完一次之后
#: `last_prompt_tokens` 归零，要再攒够 4.8 万才会压第二次 —— 也就是说
#: 这条配方**合法地**需要 ≈ `1_000_000 / 48_000 ≈ 21` 次压缩才会用完预算。
#: 8 会在第 9 次时把任务判死，而且死在超窗兜底那条路上（`ContextWindowExceeded`
#: 直接抛出）：表现为「跑得好好的长任务，突然 400 了」。
#:
#: 24 = 上面那个商向上取整再留一格余量。keep = 3 步原文意味着每次压缩都有
#: 一部分历史压不掉，实际需要的次数只会比 21 少，所以 24 是够的；
#: 而哪怕真的陷进病理循环，24 次摘要调用也是「几十块钱」量级，不是无底洞。
#:
#: 它同时是**可配**的（`ChatCompletionRequest.max_compactions`）：评测要
#: 「强制 2 次就停」时不必改常量。
DEFAULT_MAX_COMPACTIONS: Final[int] = 24
#: 对话模式（`/v1/chat/completions`）压缩时保留最近几条消息。
#:
#: 和任务模式不是一回事：对话模式没有「步」，每个单元就是一条消息，
#: 直接沿用 `DEFAULT_KEEP_RECENT_STEPS = 3` 会只留下最近 3 条 —— 一次问答之后
#: 就什么都不剩，模型连用户在问什么都不知道了。8 条约等于最新的一问一答
#: 加上前面两三轮，接得上上下文，又不至于把摘要挤没。
DEFAULT_CHAT_KEEP_RECENT_MESSAGES: Final[int] = 8

#: 对话档（`/v1/chat/completions`）的上下文预算。
#:
#: 和任务模式那条 48k 不是一回事：任务模式有服务端历史，上一步的
#: `usage.prompt_tokens` 是上游亲口给的实测值，48k 只是「该担心了」的位置。
#: 对话档的历史由客户端掌握、服务端不留状态，手里只有一串消息、没有实测值
#: 可参考，所以这里定的是一个**政策**上限：估算值到 256k 就先压一轮，
#: 不等上游拒绝。
#:
#: 为什么是 256k 而不是更小：这个数字不是「模型的窗口」，是「我们愿意让
#: 一次请求带多长」。定小了会白压 —— 还装得下就压，白丢细节又多花钱；
#: 定大了则每轮都真的顶到窗口边缘，靠兜底那条路维持，每次多一轮失败的往返。
#: 256k 落在「大部分商业 API 装得下」的区间里。真装不下时
#: `ContextWindowExceeded` 那条路仍然是兜底。
DEFAULT_CHAT_CONTEXT_TOKENS: Final[int] = 256_000

#: 每条消息除正文以外的固定开销（role 标记、分隔符）。
#:
#: 4 是 OpenAI 格式的经验值。它不影响「压不压」的精度（几千条消息才差几 k），
#: 写出来只是让下面的估算函数看起来不像在漏掉什么。
_MESSAGE_OVERHEAD_TOKENS: Final[int] = 4

#: 摘要本身的输出上限（token）。
SUMMARY_MAX_TOKENS: Final[int] = 700

#: 摘要正文超过这个字符数就截断（防模型不听话写一大篇）。
SUMMARY_MAX_CHARS: Final[int] = 6_000

#: 送给摘要器的工具结果最多保留多少字符。
#:
#: 摘要器需要的是「这一步在干什么、结果是什么」，不是文件的完整内容 ——
#: 完整内容恰恰是压缩要丢掉的东西。报错信息通常在末尾，所以留尾巴。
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
    "直接给出摘要正文，不要写「好的」「以下是摘要」这类开场白，控制在 500 字以内。\n"
    "\n"
    "===== 记录开始 =====\n"
)

_SUMMARY_TAIL: Final[str] = "\n===== 记录结束 =====\n"


@dataclass(frozen=True)
class Compacted:
    """一次压缩的结果。

    `usage` / `cost_usd` 是**摘要那次模型调用**的用量，必须计入总账 ——
    压缩不是免费的，把它藏起来会让「token 预算」变成一本假账。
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
    """这一次调用之前要不要压缩。

    `trigger_tokens` 为 `None` / `<= 0` 时永远不主动压缩（只保留「撞到超窗
    错误再压」那条路）。正常链路都带阈值（agent 循环用实测 `prompt_tokens`，
    对话模式用估算值比 256k），传 `None` 只剩测试与排查在用 —— 用途是把主动
    压缩关掉，单独验兜底那条路。
    """
    if trigger_tokens is None or trigger_tokens <= 0:
        return False
    return prompt_tokens >= trigger_tokens


def estimate_message_tokens(message: dict[str, Any]) -> int:
    """估算一条消息占多少 token（正文 + 工具调用的名字与参数 + 固定开销）。

    工具调用也要算：`arguments` 里可能是整份文件内容（`write_file`）或者一段
    代码（`run_code`），漏掉它会让估算在任务型对话上偏得很离谱。

    ## 为什么这里不用 `lab.core.tokens` 的默认口径

    默认口径是给**切片器**定的（`chunk_size=400`），它的取舍是「英文散文按
    4 字符 1 token、标点并进相邻词」。对散文确实八九不离十，但上下文里装得
    更多的是工具返回的 JSON 和代码，那两种文本的标点密度高得多 —— 拿 DeepSeek
    实测同一批样本（估算/实测）：

    | 样本 | 默认口径 | 本函数用的口径 |
    |---|---|---|
    | 中文叙述 | 1.43x | 1.43x |
    | 英文叙述 | 1.32x | 1.38x |
    | 代码 | **0.70x** | 0.96x |
    | JSON | **0.58x** | 1.03x |
    | 数字密集 | 0.72x | 0.95x |

    `>1` 是偏保守（多压一轮，安全），`<1` 是**偏乐观**（漏压，下一步直接
    撞 `ContextWindowExceeded`）。默认口径在 JSON 上少算四成，而 JSON 正是
    `search_content` / `run_code` / MCP 工具最常返回的形态。

    所以这里显式传两个费率：标点每 2 个算 1 token、数字每 2 字算 1 token。
    实测把最差的那一项从 0.58x 抬到 0.95x，而代价只是散文那侧从 1.32x
    挪到 1.38x —— 依然是「宁可多压一次」的安全方向。

    **不动 `lab.core.tokens` 的默认值**：切片边界与已入库的向量、评测基线
    绑在一起，改那一边会把整批基线数字一起挪走。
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

    这不是「差 ±15%」那么窄的一条带子 —— 实测随文本形态摆得很开（见
    `estimate_message_tokens` 那张表：散文偏保守一两成，默认口径下的 JSON
    偏乐观四成）。所以拿它跟 `DEFAULT_CHAT_CONTEXT_TOKENS` 比时要记得：
    这是个**政策**判断，不是硬保证 —— 真的估低了，上游那条
    `ContextWindowExceeded` 仍然兜得住，只是要多付一个失败的往返。
    """
    return sum(estimate_message_tokens(message) for message in messages)


def split_units(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """把历史切成不可再分的单元。

    一个单元 = 一条 assistant 消息 + 紧跟其后的所有 `role=tool` 消息。
    没有工具调用的消息（user / assistant / system）各自成一个单元。

    为什么必须这样切：只裁 `role=tool` 而不裁它对应的 assistant 消息，
    上游会 400（错误原文见模块 docstring）。反过来只裁 assistant 留 tool
    更糟 —— 孤立 tool 消息同样非法。

    这不是「尽量成对」的启发式，而是**结构上不可能拆开**：单元边界就是
    消息序列里唯一合法的裁剪点。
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

    看**开头**那条而不是看最后一条：模型一轮可以发起多个并行 tool_calls
    （读三个文件是常见写法），结果就是连着回来三条 `role=tool`。如果判
    `unit[-1]`，第二条 tool 进来时末尾已经变成 tool 消息、判断为 False，
    于是每条 tool 各自成立一个单元 —— 拆出来的历史里全是孤立 tool 消息，
    上游直接 400。这个 bug 只在并行 tool_calls 时出现，短对话测不出来。
    """
    if not unit:
        return False
    first = unit[0]
    return first.get("role") == "assistant" and bool(first.get("tool_calls"))


def render_unit(unit: list[dict[str, Any]]) -> str:
    """把一个单元渲染成给摘要器看的纯文本。

    工具结果只留头尾各 250 字：摘要需要知道「跑出来了什么 / 报了什么错」，
    不需要文件的全部内容 —— 那正是要丢掉的东西。
    """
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


# 摘要消息的注入前缀。
#
# 抽成常量 + 函数的唯一理由是**两处要用**：任务模式的循环（这里）和对话模式的
# `/v1/chat/completions`（超窗时压缩历史）。两处各写一份的话，改文案必然漏一处，
# 而漏掉的那处会变成「模型看到一段没有上下文说明的摘要」，表现是它把摘要当成
# 用户的新指令。文案本身也要说清三件事：这是什么、原文去哪了、接下来该干什么。
_SUMMARY_PREFIX: Final[str] = (
    "（以下是这次任务早期步骤的摘要。原始消息因为太长已经从上下文里移除，"
    "但任务本身还在继续 —— 请基于这份摘要和后面保留的原文继续工作。）"
)


def summary_message(summary: str) -> dict[str, Any]:
    """把一段摘要包成可以塞进 `messages` 的消息。

    用 `role="user"` 而不是 `assistant`：这条是「注入给模型看的背景」，
    不是模型自己说过的话。用 assistant 会污染它对自己历史的认知 ——
    它会开始把摘要里的结论当成自己的原话引用，还会以为自己已经做过摘要里
    写的事（有些确实做过，有些只是被摘要器归纳了）。
    """
    return {"role": "user", "content": f"{_SUMMARY_PREFIX}\n\n{summary}"}


def inject_context_summary(
    messages: list[dict[str, Any]], summary: str | None
) -> list[dict[str, Any]]:
    """把客户端带回来的摘要插进历史（在 system 之后、正文之前）。

    为什么要客户端带回来：压缩发生在我们这一侧的历史副本里，请求一结束那份
    副本就没有了。下一次请求的历史由前端重新拼，如果它已经把「被摘要覆盖的
    那些轮次」丢掉却不把摘要带上，模型就会莫名其妙地失忆 —— 而且**不会报错**，
    表现只是「它忘了前面说的」。

    插在 system 之后而不是最前面：system 定的是「你是谁、怎么做事」，
    摘要描述的是「这次对话到哪一步了」，顺序反了模型会拿任务摘要去覆盖人设。

    纯函数：返回新列表，不改入参。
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
        # 连摘要请求本身都会超窗时，只能硬截 —— 保留开头（任务要求在这里）
        # 和结尾（最近的进展在这里）。中间那段的细节就这样丢掉，
        # 但至少摘要还能拿到任务是什么、最后卡在哪。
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
    """同步压缩历史。**返回值是新的完整历史**，调用方整体替换。

    返回 `None` 表示「没什么可压的」—— 单元数不比对折还多的时候压了也是白压，
    反而每次多花一次模型调用。调用方拿到 `None` 就当本次不需要压缩。

    这是一个**阻塞**调用（`client.complete` 是同步的），必须从
    `asyncio.to_thread` 里进来，否则会卡住整个事件循环。

    压缩失败时抛异常，由调用方决定怎么办。**本函数不吞异常**：摘要拿到空串
    说明上游出了问题，静默地「什么都不改」会让循环看起来压缩过了、实际
    还带着满窗历史继续发，下一次调用照样 400 —— 那种失败比直接报错难查得多。
    """
    keep = max(1, keep_recent)
    units = split_units(messages)
    # 第一个单元是 system（如果有的话），永远不进摘要、也不会被裁掉。
    system_unit: list[dict[str, Any]] = []
    if units and units[0] and units[0][0].get("role") == "system":
        system_unit = units.pop(0)

    # 保留尾部 + 至少留 1 个单元给摘要器，否则这次压缩没有意义。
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

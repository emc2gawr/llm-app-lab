"""W7-M3：手写 Agent 循环（状态机 + 四道护栏）。

这个模块就是课程 D1 要求「手写 ≤150 行最小循环」的那部分，只是补齐了护栏。
刻意不引入 LangGraph / LangChain：本仓库的 `LLMClient` 已经把熔断、重试、
并发闸门、成本记账四件事组合好了，任何框架都会旁路它们；而 W7 要交付的正是
「循环怎么控制」这件事，套框架就等于把它藏起来。

## 三种停止原因，只有一种是「正常结束」

| stop_reason | 触发条件 | 有没有最终回答 |
|---|---|---|
| `final` | 模型某轮不再返回 `tool_calls` | 有，就是那轮的 `content` |
| `max_steps` | 显式给了步数上限且跑满（默认不限） | 靠最后一轮「摘掉 tools 强制总结」补 |
| `token_budget` | 累计 token 超过 `token_budget` | 同上 |

为什么 `final` 那一轮**不能再调一次 `client.stream()`**：模型在这一轮已经给出了
完整回答（就在 `response.content` 里）。再流式调一遍等于让模型重新生成一次，
既多花钱又多等一个往返，而且两次生成的措辞会不一样 —— 前端已经收到第一份文本，
再收到第二份就会重复。只有被护栏打断时，历史里根本没有最终回答，才必须补一轮。

## 四道护栏各自的依据

1. **步数不设上限**（`max_steps = None`）：什么时候停由数据决定，不由计数器决定 ——
   模型不再调工具（`final`）或者撞上 token 预算才停。以前那个 6 是给问答标定的
   （D5 里最长链路 3 步，留一倍余量），但那是「问一句答一句」的形状；
   「写代码 → 跑 → 读报错 → 改 → 再跑」跑三十步是常态，而下一步要几步取决于
   模型撞了几次墙。**放开步数有一个前提：上下文压缩**（见 `lab.agent.compaction`），
   否则历史每步重发，十几步之后必撑爆窗口。
2. **重复调用**：同 `(工具名, 规范化参数)` **连续**第 1 次正常执行，连续第 2 次
   仍执行但在结果末尾追加提示（给模型一次自我纠正的机会），连续第 3 次直接拦下
   不执行。实测模型确实会「同一个参数原样再试一次」—— 它以为自己上一轮没调到，
   所以第 2 次不能直接拦，否则它永远学不到「参数要改」。**只数连续**，不是全程
   累计：模型查完工单再去查设备、回头又查一次工单，那是正常的取证顺序，不是
   死循环；全程累计会把它误判成重复。真正「A、B、A、B」来回震荡的情况由
   `token_budget` 兜住（步数已经不设限了）。
3. **`token_budget = 1_000_000`**：步数不设限之后，「跑飞了」就只剩这一道闸。
   这不是「一个任务该花多少」，而是「什么时候该认为它卡住了」：模型陷入
   「改一行 → 跑 → 报错 → 改回来」的循环时，没有步数上限意味着它可以跑到
   天荒地老。1M token 对 deepseek-flash 大约是几毛钱，本地模型则是零成本 ——
   真撞上这个数，几乎一定是循环而不是任务。
4. **`tool_timeout_s = 30.0`**：前三道管的是「轮数、重复、总量」，都不管
   「某一步内部卡住不返回」。工具是裸 await，没有超时的话一个网络挂死的
   工具会让整个请求一直挂到网关掐连接 —— 用户看到的是一直转圈，日志里
   什么都不报（因为请求还没结束）。实测 5 个内置工具全部在 0.1 ms 量级，
   最慢的 `search_knowledge` 也就 28.6–90.4 ms，30 s 是给真故障留的，
   不是紧预算。超时按「工具调用」计，不按「一步」计：一步里可能并行打了
   多个工具，一个卡住不该连累其他工具的结果。

   这是**默认值**：工具自己在 `ToolSpec.timeout_s` 上声明了上限就用它自己的
   （W8-B1 加的）。接进来的 MCP 工具要起子进程、连远端，30 秒经常不够；
   把全局值调大到 3 分钟又会让 `calculate` 卡住时白等 3 分钟。两边都不是
   想要的，所以让工具自己声明。
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from lab.agent import compaction, deadline
from lab.agent.approval import (
    DEFAULT_APPROVAL_TIMEOUT_S,
    ApprovalBroker,
    ApprovalOutcome,
)
from lab.agent.compaction import (
    DEFAULT_COMPACT_TRIGGER_TOKENS,
    DEFAULT_KEEP_RECENT_STEPS,
    DEFAULT_MAX_COMPACTIONS,
    needs_compaction,
)
from lab.agent.tools import ToolRegistry, ToolResult
from lab.core.client import LLMClient
from lab.core.errors import ContextWindowExceeded
from lab.providers.base import LLMResponse

logger = logging.getLogger(__name__)

#: 步数上限。`None` = 不设上限。依据见模块 docstring 第 1 条。
#:
#: 这里只有一套值：`/v1/agent/chat` 就是这条链路，没有第二种配方。
#: 一问一答的对话走的是另一条路（`/v1/chat/completions`），它压根不进这个循环。
DEFAULT_MAX_STEPS: Final[int | None] = None

#: 累计 token 上限（prompt + completion 都算，连压缩那次调用也算）。
#:
#: 依据见模块 docstring 第 3 条：这不是「一个任务该花多少」，是「跑飞了拉闸」。
DEFAULT_TOKEN_BUDGET: Final[int] = 1_000_000

#: 同一 `(工具名, 参数)` 允许连续执行的次数；第 `max_repeats + 1` 次会被拦下。
#:
#: 为什么是 4 而不是 2：「改完文件重跑同一条命令」的参数往往完全一样
#: （`{"path": "check.py"}`），第 3 次就被 `blocked` 了。而这里恰恰是**最该
#: 允许**的行为 —— 改了文件、命令没变，正是验证修复的方式。放到 4 仍然能拦住
#: 真正的死循环（同样的输入连跑 5 次不可能有新结果）。
DEFAULT_MAX_REPEATS: Final[int] = 4

#: 单个工具的墙钟上限（秒）。依据见模块 docstring 第 4 条。
DEFAULT_TOOL_TIMEOUT_S: Final[float] = 30.0

#: 第 2 次同参调用时追加到工具结果末尾的提示。
REPEAT_HINT: Final[str] = (
    "（注意：本次调用与上一轮参数完全相同。如果是上一次的结果不对，"
    "请换参数或换工具；如果信息已经够用，请直接作答。) "
)

#: 兜底系统提示。调用方已有 system 消息时不会重复注入。
#:
#: 第 5、6 条是浏览器真机验收后补的。原来的 4 条只在"要不要调工具"上给规则，
#: 没写"检索空结果该怎么办"，模型就用最省事的解释填了这个空白 —— 实测带对话
#: 历史问「对比 2025Q1 与 2026Q1 核心 CPI 差多少」，3 次里只有 1 次答对：
#: 另两次一次完全不检索、一次只检索 1 回就断言「库里没有可比数据」，
#: 而实际上 6 份央行报告都在库里（chunk 级检索一次宽泛提问捞不全）。
#: 加上"拆成单个事实重查、连续两次不同角度都空才可以说没有"之后 3/3 正确
#: （`_webui_stage/ops/probe-prompt-ab.py`）。
DEFAULT_SYSTEM_PROMPT: Final[str] = (
    "你是一个严谨的助手，可以使用工具。规则：\n"
    "1. 涉及任何数字计算（差值、增长率、百分比、同比环比）必须先调用 calculate，不要心算。\n"
    "2. 文档类问题必须先调用检索工具，不要凭记忆回答。\n"
    "3. 工具返回 ToolError 时先判断原因：参数错就改参数，业务拒绝就如实告知用户，不要重复同一调用。\n"
    "4. 始终用中文回答。\n"
    "5. 检索一次没捞到不能直接说『没有』：把问题拆成单个事实分开查"
    "（对比两个季度就分两次查、每次只问一个季度），并换关键词再试。\n"
    "6. 只有连续两次不同角度的检索都没有结果，才可以告诉用户库里没有这份数据。\n"
    "7. 需要验证代码能不能跑时用 run_code 真跑一遍，不要靠猜。报错信息里已经"
    "写清了哪一行、什么错误，照着改；改完再跑，直到跑通或者确定改不动。\n"
    "8. 不要用完全相同的参数重复调用同一个工具：结果不会变。"
    "已经试过两次还是不行，就把现状和卡点讲清楚。"
    "9. 一件要两步以上才能做完的事，先用 todo_write 列出计划再动手；"
    "每做完一步就更新状态。只做一件事的小任务不用列。"
)

#: 被护栏打断时，追加到历史末尾用于强制总结的用户消息。
_FORCE_SUMMARY_PROMPT: Final[str] = (
    "（系统提示）工具调用次数或 token 预算已达上限。请不要再调用任何工具，"
    "仅根据上面已经获得的信息，用中文给出最终回答。"
    "如果信息不足以回答，直接说明缺什么，不要编造。"
)

StopReason = Literal["final", "max_steps", "token_budget"]


# --------------------------------------------------------------------- 轨迹结构


@dataclass
class StepTrace:
    """一步的轨迹，直接对应落库 `meta.steps[i]`。

    字段照 smolagents 的 `ActionStep`（`memory.py:51-64`）减项得来：它记了 13 个
    字段（含 code_action、observations_images、token_usage 明细等），我们不用
    CodeAgent 也不需要图片，留下「轮次 / 调了什么 / 拿到什么 / 花了多久 / 是不是
    最终轮」这五项。**`is_final` 必须留着**：否则前端展开一条跑满步数的轨迹和
    一条正常结束的轨迹长得一模一样，看不出它是被护栏截断的。
    """

    step: int
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    observations: list[dict[str, Any]] = field(default_factory=list)
    tokens: int = 0
    duration_ms: float = 0.0
    is_final: bool = False
    # 这一步模型的思考链。落库之后刷新页面还能看到「当时为什么这么调」，
    # 而它本身不是一步：界面上插在工具行之间，计数器不认它。
    reasoning: str = ""

    def to_dict(self) -> dict[str, Any]:
        """转成可直接 `json.dumps` 的 dict（落 `chat_messages.meta`）。"""
        return {
            "step": self.step,
            "tool_calls": self.tool_calls,
            "observations": self.observations,
            "tokens": self.tokens,
            "duration_ms": round(self.duration_ms, 2),
            "is_final": self.is_final,
            "reasoning": self.reasoning,
        }


# --------------------------------------------------------------------- 事件定义


@dataclass(frozen=True)
class StepStarted:
    """一轮决策开始。前端可以据此把「思考中」的计时器归零。"""

    step: int


@dataclass(frozen=True)
class ThoughtLogged:
    """一步的思考链（推理模型才有）。

    **不是一步**：它插在工具调用之间显示，但既不开始一步、也不计入步数 ——
    步数由 `StepStarted` 决定，界面上的计数器只数工具调用。
    """

    step: int
    text: str


@dataclass(frozen=True)
class ToolCallRequested:
    """模型要求调用某个工具。**这是模型说的话，不是执行结果。**"""

    step: int
    call_id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class ToolExecuted:
    """工具执行完毕（含被拦下的情况）。`ok=False` 时 `error` 有值。"""

    step: int
    call_id: str
    name: str
    ok: bool
    content: str
    error: str | None
    duration_ms: float
    #: 是否因为「同参重复」被拦下。前端要能区分「工具自己失败」和「我们拦的」。
    blocked: bool = False
    #: 这个写操作的审批结局（`allowed-once` / `rejected` / `cancelled` /
    #: `unavailable`）；只读工具与「没走审批就拦下」的情况为 `None`。
    #:
    #: 前端靠它区分三种「工具没成功」：用户拒绝（`rejected`）、等超时
    #: （`unavailable`）、工具自己报错（`None` + ok=False）。三者的补救动作
    #: 完全不同，混成一个「失败」会让用户反复重试一个永远不会成功的操作。
    approval: str | None = None
    #: 工具自己给的结构化附加信息（`ToolResult.data`）。**不发给模型**，
    #: 只往前走给 SSE 帧和落库的 `meta`。目前唯一的用户是 `todo_write`
    #: 的待办清单：模型看的是渲染好的文本，界面要的是那份数组。
    data: dict[str, Any] | None = None


@dataclass(frozen=True)
class ApprovalRequested:
    """写操作要用户点头。**不含参数副本**（照 DSH `refs/approval.md:53`）。

    审批要和「已经推给前端的那个 tool_call 帧」通过 `call_id` 关联，前端从
    那一帧里拿参数渲染卡片。为什么不在审批帧里再带一份参数：两份参数就有
    漂移的可能，而漂移的后果是「用户批准的是 A，执行的是 B」—— 这种 bug
    没有任何症状，直到文件被写坏才会发现。

    这里仍然带 `arguments` 的**摘要**（`preview`），只给日志和人看的：
    参数太长时截断，且明说它不用于执行。
    """

    step: int
    call_id: str
    request_id: str
    name: str
    #: 给日志/排查用的一段参数预览，**不是**执行依据。执行一律用原 tool_call。
    preview: str = ""


@dataclass(frozen=True)
class TextDelta:
    """一段最终回答的文本增量。"""

    text: str


@dataclass(frozen=True)
class UsageReported:
    """一轮的用量。非流式轮与兜底流式轮都会发，累计值由调用方自己加。

    除了 token 与成本，还带 `provider` / `cached_tokens` / `latency_ms` 三项：
    API 层要按「每次模型调用一条 UsageRecord」记账（`/admin/usage` 的
    `by_model` 与 `cached_tokens` 统计全靠它）。这三项要是缺了，账本能记但会
    静默记错 —— provider 空串、命中缓存的那轮成本算成没缓存、延迟是 0。
    """

    step: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float
    model: str
    provider: str = ""
    cached_tokens: int = 0
    latency_ms: int = 0


@dataclass(frozen=True)
class ContextCompacted:
    """早期的对话段被摘要替换掉了。前端据此在时间线上插一条分隔说明。

    `dropped` / `kept` 是**消息条数**，不是 token：这里要回答的是「丢了多大一块
    历史」，条数就够看，给 token 数反而需要一个我们没法准确算的值。
    """

    step: int
    dropped: int
    kept: int
    summary_chars: int
    #: 摘要正文。**必须带出去**：服务端不留历史，客户端把被删掉的轮次过滤之后
    #: 就没有第二份记录了。只发 `summary_chars` 等于告诉前端「我删了一些东西，
    #: 但删的是什么不告诉你」—— 下次请求补不回来，模型就真失忆了。
    #: 这也意味着这个事件不再只是给界面看的（见 `_compacted_frame` 的说明）。
    summary: str
    #: `proactive` = 每步前按阈值主动压；`overflow` = 撞上上游 400 才压。
    #: 两者对用户是同一件事，分开只是为了排查时能看出阈值定得准不准。
    reason: Literal["proactive", "overflow"]


@dataclass(frozen=True)
class AgentFinished:
    """循环结束。`steps` 就是落库用的轨迹。"""

    stop_reason: StopReason
    steps: tuple[StepTrace, ...]
    total_tokens: int
    total_cost_usd: float
    content: str


#: 循环吐出的事件联合类型。API 层按 `isinstance` 分派成 SSE 帧。
AgentEvent = (
    ApprovalRequested
    | StepStarted
    | ThoughtLogged
    | ToolCallRequested
    | ToolExecuted
    | TextDelta
    | UsageReported
    | ContextCompacted
    | AgentFinished
)


# --------------------------------------------------------------- 消息构造（导出）


def build_assistant_message(response: LLMResponse) -> dict[str, Any]:
    """把 `LLMResponse` 还原成能回填给上游的 assistant 消息。

    **`tool_calls` 必须原样带上**：上游靠它判断「这一轮确实调过工具」。只回填
    `role="tool"` 而 assistant 消息里没有 `tool_calls`，上游会认为那些 tool 消息
    是无主之物，直接 400（实测报错原文：
    `An assistant message with 'tool_calls' must be followed by tool messages ...`）。

    `content` 即使为空串也要带键：实测模型会在返回 `tool_calls` 的同时给一段
    英文 preamble，也会给空串，两种都不能省掉这个键。
    """
    message: dict[str, Any] = {"role": "assistant", "content": response.content or ""}
    if response.tool_calls:
        message["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in response.tool_calls
        ]
    return message


def build_tool_message(call_id: str, result: ToolResult) -> dict[str, Any]:
    """构造一条 `role="tool"` 消息。`content` 必须是字符串（不能是对象）。"""
    return {
        "role": "tool",
        "tool_call_id": call_id,
        "content": result.to_tool_message(),
    }


def canonical_arguments(arguments: str | dict[str, Any]) -> str:
    """把参数规范化成一个可比较的字符串，用于重复调用检测。

    为什么不能直接拿原始 JSON 字符串比：模型每次重新生成的 JSON 空格、键的顺序
    都可能不同（`{"a":1,"b":2}` vs `{"b": 2, "a": 1}`），直接比字符串会漏判，
    于是同一个无用调用可以无限重复。

    坏 JSON 原样返回：反正工具层会拒掉它，那也算一次「调用失败」，
    异常处理路径不需要去重。
    """
    if isinstance(arguments, dict):
        parsed: Any = arguments
    else:
        text = (arguments or "").strip()
        if not text:
            return "{}"
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return text
    try:
        return json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return str(parsed)


# ------------------------------------------------------------------ 内部小工具


def _next_or_none(iterator: Iterator[str]) -> str | None:
    """在线程池里取下一块。

    `StopIteration` 不能跨线程传播（在 `run_in_executor` 里会变成
    `RuntimeError: coroutine raised StopIteration`），所以换成 `None` 哨兵。
    与 `lab.api.main._next_or_none` 同一套理由。
    """
    try:
        return next(iterator)
    except StopIteration:
        return None


def _close_iterator(iterator: Iterator[str]) -> None:
    close = getattr(iterator, "close", None)
    if callable(close):
        close()


def _ensure_system_prompt(
    messages: list[dict[str, Any]], system_prompt: str | None
) -> list[dict[str, Any]]:
    """调用方没给 system 消息时补一条默认的（因为工具说明需要它）。"""
    history = [dict(message) for message in messages]
    if system_prompt is None:
        return history
    if any(message.get("role") == "system" for message in history):
        return history
    return [{"role": "system", "content": system_prompt}, *history]


def _apply_repeat_hint(result: ToolResult) -> ToolResult:
    """给第 2 次同参调用的结果追加提示。

    `ok=True` 往 `content` 加，`ok=False` 往 `error` 加 —— 直接改 `content` 会让
    `to_tool_message()` 在失败分支里丢掉提示。
    """
    if result.ok:
        return result.model_copy(update={"content": f"{result.content}\n\n{REPEAT_HINT}"})
    return result.model_copy(update={"error": f"{result.error or ''}\n\n{REPEAT_HINT}"})


def _format_timeout(timeout_s: float) -> str:
    """超时秒数的人类可读写法。

    小于 1 秒必须保留小数：`ToolSpec.timeout_s` 允许工具自己声明很短的预算，
    写死 `:.0f` 会印出「工具执行超时（0 秒未返回）」—— 用户看到 0 秒会以为
    是程序错了，而不是这个工具本来就只给了 0.5 秒。
    """
    if timeout_s < 1:
        return f"{timeout_s:.2f}".rstrip("0").rstrip(".")
    return f"{timeout_s:.0f}"


def _tool_timeout_result(name: str, timeout_s: float) -> ToolResult:
    """超时后的工具结果：转成模型可读文本，而不是抛异常。

    抛异常会让整个 HTTP 请求 500/502，而「一个工具慢了」不该让用户丢掉
    已经跑出来的前几步结果。转成 `role=tool` 的错误文本喂回去，模型还能
    用别的信息作答 —— 这与课程点名要防的「工具报错直接 raise」是同一个原则。
    """
    return ToolResult(
        ok=False,
        error=(
            f"工具执行超时（{_format_timeout(timeout_s)} 秒未返回），已放弃：{name}。"
            "不要用同样的参数重试，改用其它工具或直接用已有信息作答。"
        ),
        data={"tool": name, "timeout": True},
    )


def _approval_preview(arguments: str) -> str:
    """审批帧里给人和日志看的参数摘要。

    它**不用于执行**（执行一律用原始 `tool_call` 的 arguments）：
    参数副本一旦被执行路径使用，就有了「用户看着 A 批准、实际执行 B」的可能。
    这里只截断到 400 字，够看出「要写哪个文件、大概写什么」。
    """
    text = arguments.strip()
    if len(text) <= 400:
        return text
    return text[:400] + "…"


def _register_approval(
    approvals: ApprovalBroker, call_id: str
) -> tuple[str | None, asyncio.Future[ApprovalOutcome]]:
    """登记一次审批。broker 满时返回 `(None, 一个已完成的 future)`。

    这里**不抛异常**：待审堆积是运行状况问题，不该让整轮对话 500 ——
    这一次写操作被拒绝、模型换个方式继续，是更好的降级。
    返回的 future 必须在两个分支上都有值，调用方才能安全地传下去。
    """
    try:
        return approvals.request(call_id=call_id)
    except Exception as exc:  # noqa: BLE001 - 登记失败也只是拒绝一次写操作
        logger.warning("审批登记失败，按拒绝处理：%s", exc)
        placeholder: asyncio.Future[ApprovalOutcome] = asyncio.get_running_loop().create_future()
        placeholder.set_result("unavailable")
        return None, placeholder


async def _wait_for_approval(
    approvals: ApprovalBroker,
    *,
    request_id: str,
    future: asyncio.Future[ApprovalOutcome],
    timeout_s: float,
) -> ApprovalOutcome:
    """等这次审批的答复。**任何异常都收敛成 `unavailable`（= 拒绝）。**

    三个出口都必须落在拒绝上：
    - `TimeoutError`：等到超时没人点 → `unavailable`
    - 协程被取消（前端断开）→ 先撤回这张单，再把 `CancelledError` 原样抛出去
    - 其他意外异常 → `unavailable`

    第二条最容易写错：`except Exception` 抓不住 `CancelledError`（它是
    `BaseException`），所以取消路径**必须**单独处理，否则 broker 里会留一张
    永远不 resolve 的单子 —— 而它的症状只是「内存缓慢增长」，几个月都发现不了。
    """
    try:
        return await asyncio.wait_for(future, timeout=timeout_s)
    except TimeoutError:
        logger.info("审批超时：%s（%.0f 秒内没有答复）", request_id, timeout_s)
        return "unavailable"
    except asyncio.CancelledError:
        approvals.cancel(request_id)
        raise
    except Exception as exc:  # noqa: BLE001 - 任何意外都按拒绝处理
        logger.warning("等待审批时出错，按拒绝处理：%s", exc)
        return "unavailable"
    finally:
        # 无论走哪条路都把条目从 broker 里摘掉。超时那一支 `wait_for` 已经
        # cancel 了 future，但字典里的条目还在；`cancel` 对已 done 的 future
        # 是 no-op，所以正常答复路径重复调用也没问题。
        approvals.cancel(request_id)


def _approval_rejected_result(name: str, outcome: str, timeout_s: float) -> ToolResult:
    """审批没通过时喂给模型的结果。**四种结局都要有各自的说法。**

    一律 ok=False 是 fail-closed 的落地：只有 `allowed-once` 那一条分支会走到
    真正的执行，其余全部在这里变成一条可读的拒绝。写成
    `if outcome != "rejected": 放行` 那种反向判断，就意味着一句拼错的结局字符串
    会打开闸门 —— 白名单是唯一安全的写法。

    「让模型知道别重试」比「说清为什么」更重要：模型看到 `ok=False` 后的默认反应
    是换个参数再试一次，而审批被人类拒绝之后再试一百次也不会通过。
    """
    if outcome == "rejected":
        error = (
            f"用户拒绝了这个操作，{name} 没有执行，文件没有任何改动。"
            "不要重试同一个操作，也不要换个写法绕过去；"
            "如需继续，请先向用户说明你打算做什么并征求同意。"
        )
    elif outcome == "cancelled":
        error = (
            f"这个操作被取消了（会话中断或页面关闭），{name} 没有执行，文件没有任何改动。"
            "不要重试；如果用户还需要它，请重新询问。"
        )
    else:  # unavailable
        error = (
            f"审批没有拿到答复（{_format_timeout(timeout_s)} 秒内无人确认），"
            f"{name} 没有执行，文件没有任何改动。"
            "这不代表用户拒绝了，也不代表成功；请告知用户这个操作没有被执行，不要自行重试。"
        )
    return ToolResult(ok=False, error=error, data={"tool": name, "approval": outcome})


def _grace_for(budget: float) -> float:
    """协作式期限要比硬超时**早一点**到，给收尾留出余量。

    看完这个函数的调用点再回来看这一句：工具里有 `to_thread`，硬超时
    （`wait_for`）只能让我们不再等它，停不掉那个线程。所以这里在硬超时之前先
    把「截止时刻」塞进上下文，工具自己查到点就收尾，返回一份**不完整但说明
    了为什么不完整**的结果。差这一段余量，两种结局是：

    - 有期限：模型收到「搜了 12 个文件，到时间上限就停了，后面的没搜」；
    - 没有期限：模型收到「工具超时」，什么都拿不到，只能换个参数重来一遍。

    前者能继续干活，后者只能重试。余量取 `min(1 秒, budget 的 20%)`：1 秒够一次
    `splitlines()` 的收尾，而给小 budget（测试里会传 0.05）时按比例缩，不会把
    期限压到 0 以下。
    """
    return min(1.0, max(budget, 0.0) * 0.2)


async def _invoke_with_timeout(
    registry: ToolRegistry,
    name: str,
    arguments: str,
    timeout_s: float,
) -> ToolResult:
    """执行工具，超过 `timeout_s` 就收尾并返回可读错误。

    `timeout_s` 是**调用方给的默认值**；工具自己在 `ToolSpec.timeout_s` 上声明了
    上限的话，用它自己的。取法走 `registry.timeout_for()`，它对未知工具名不抛异常
    （原因见那个函数的 docstring）：模型瞎编工具名是**正常输入**，那条路径要
    走到 `invoke()` 里「没有名为 X 的工具。可用工具：…」的分支，不能在这里就炸。

    ## 这里的超时分两层，别再写混

    原来这段 docstring 写的是「`wait_for` 是能真正取消上游的，handler 内部没有
    `to_thread`」——**对 7 个文件工具和 `run_code` 全部不成立**，它们是
    `await asyncio.to_thread(...)`。`wait_for` 对它们只做得到一件事：我们不再等
    那个 await。线程还在跑，而且跑在**共享**默认线程池（`min(32, cpu+4)`）里 ——
    几次超时的目录遍历就能把它占满，之后整个进程的 `to_thread` 都要排队。

    现在的结构是：

    1. `deadline.arm` 在进入工具前设一个比硬超时早一点的截止时刻（走
       `ContextVar`，`asyncio.to_thread` 会复制上下文，工作线程里读得到）；
    2. 遍历型工具在自己的循环里查 `deadline.passed`，到点就带着「结果不完整」
       的说明正常返回；
    3. `wait_for` 仍然留着 —— 它兜的是**不查期限**的工具（不会自己停的那种）。
       对这类工具它的语义没有变：放弃等待，拿一个可读的错误。

    换句话说：`wait_for` 不再是唯一手段，但也不能删 —— 删了就没有最后一道闸。
    """
    budget = registry.timeout_for(name, timeout_s)
    with deadline.arm(max(budget - _grace_for(budget), 0.0)):
        try:
            return await asyncio.wait_for(registry.invoke(name, arguments), timeout=budget)
        except TimeoutError:
            return _tool_timeout_result(name, budget)


# ------------------------------------------------------------------ 上下文压缩


async def _compact_blocking(
    history: list[dict[str, Any]],
    *,
    client: LLMClient,
    model: str | None,
    keep_recent: int,
) -> compaction.Compacted | None:
    """同步压缩的入口，**只能从 `asyncio.to_thread` 调**。

    单独包一层是为了让 `functools.partial` 能干净地绑参数（`to_thread` 只吃
    位置参数），也为了让「这是个阻塞调用」在调用点上看得见。
    """
    return await asyncio.to_thread(
        functools.partial(
            compaction.compact_history,
            client=client,
            model=model,
            keep_recent=keep_recent,
        ),
        history,
    )


#: 压缩失败后至少隔多少步再试。
#:
#: 不隔的话：阈值没变（还是那个 `last_prompt_tokens`），下一步立刻又满足条件，
#: 于是每一步都发一次注定失败的摘要请求 —— 本来只是「优化没做成」，
#: 会变成「每一步多花一次调用的钱」。隔几步的意义是让循环先用手上的历史往前走，
#: 走不动了自然会撞超窗，那条路是必压的。
_COMPACTION_BACKOFF_STEPS: Final[int] = 3


async def _maybe_compact(
    history: list[dict[str, Any]],
    *,
    client: LLMClient,
    model: str | None,
    keep_recent: int,
    step: int,
    reason: Literal["proactive", "overflow"],
) -> tuple[list[dict[str, Any]], compaction.Compacted] | None:
    """压缩一次。成功返回 `(新历史, 结果)`，失败返回 `None`。

    **失败绝不抛出**：压缩是优化，优化失败不该让用户的整个任务失败。
    失败时往历史里追一条 tool 结果告诉模型「上下文太长了，说简短点」——
    这样模型至少能自己减负，而不是我们默默放弃然后下一步照旧 400。
    """
    try:
        compacted = await _compact_blocking(
            history, client=client, model=model, keep_recent=keep_recent
        )
    except Exception as exc:  # noqa: BLE001 - 压缩失败只能降级，不能中断任务
        logger.warning("第 %d 步上下文压缩失败（%s），继续用原历史：%s", step, reason, exc)
        # 告诉模型「上下文压不动了」——它能据此自己减负（说简短点、别贴长内容），
        # 这比我们默默放弃、然后下一步照旧被拒绝要有用。
        history.append(
            {
                "role": "user",
                "content": (
                    f"（系统提示）上下文压缩失败了（{type(exc).__name__}: {exc}）。"
                    "历史没有被改动，但对话可能因为太长而被上游拒绝 —— "
                    "请尽量给出简短的结果，不要再读大文件或贴长段内容。"
                ),
            }
        )
        return None
    if compacted is None:
        # 没什么可压的（单元太少）。这不是错误，静默跳过。
        logger.info("第 %d 步上下文压缩跳过（%s）：可压的历史不够一段", step, reason)
        return None
    logger.info(
        "第 %d 步上下文压缩完成（%s）：丢弃 %d 条，保留 %d 条，摘要 %d 字",
        step,
        reason,
        compacted.dropped,
        compacted.kept,
        len(compacted.summary),
    )
    return compacted.messages, compacted


# ------------------------------------------------------------------------ 主循环


async def run_agent(
    *,
    client: LLMClient,
    registry: ToolRegistry,
    messages: list[dict[str, Any]],
    model: str | None = None,
    temperature: float = 0.0,
    max_tokens: int | None = None,
    max_steps: int | None = DEFAULT_MAX_STEPS,
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    max_repeats: int = DEFAULT_MAX_REPEATS,
    tool_timeout_s: float = DEFAULT_TOOL_TIMEOUT_S,
    system_prompt: str | None = DEFAULT_SYSTEM_PROMPT,
    approvals: ApprovalBroker | None = None,
    approval_timeout_s: float = DEFAULT_APPROVAL_TIMEOUT_S,
    compact_trigger_tokens: int | None = DEFAULT_COMPACT_TRIGGER_TOKENS,
    keep_recent_steps: int = DEFAULT_KEEP_RECENT_STEPS,
    max_compactions: int = DEFAULT_MAX_COMPACTIONS,
) -> AsyncIterator[AgentEvent]:
    """跑一轮完整对话，吐出事件流。

    为什么是 `async def` + `AsyncIterator` 而不是返回一个列表：M5 要一边跑一边把
    工具轨迹推给前端，用户得看见「正在查工单…」。返回列表就只能等全部结束。

    为什么 LLM 调用走 `asyncio.to_thread`：`LLMClient.complete` / `stream` 是同步
    的（`httpx.Client`），直接在协程里调会把整个事件循环卡住 —— 同一进程里的其他
    请求、心跳、`[DONE]` 全都停摆。用 `to_thread` 而不是 `run_in_executor(None, ...)`
    是因为前者会把 `contextvars` 一起带过去，日志里的 request_id 不会丢。

    异常不在这里吞掉：`ProviderError` 该让 API 层统一转 SSE error 帧，
    循环自己捕获会把「上游全挂了」伪装成「模型答了个空」。

    ## 审批（W8-B3）

    `approvals` 为 `None` 时**不做任何审批**，写工具照常执行 —— 这条是给单测和
    脚本用的：造一个 `ApprovalBroker` 只为了测一个读工具毫无意义。

    只要传了 broker，`needs_approval` 的工具在执行前就会 `yield` 一个
    `ApprovalRequested`，然后 `await` 用户答复（`approval_timeout_s` 上限）。
    超时**不是**放行：转成 `unavailable` → 拒绝。整条链路是 fail-closed 的，
    只有 `outcome == "allowed-once"` 才会走到 `registry.invoke`。

    审批事件**不进对话历史、不进 `meta.steps`**（照 DSH
    `refs/approval.md` 的 log-only 原则）。模型只看到最终那条 tool 结果 ——
    否则模型会学会「描述审批过程」，而用户根本没在看对话窗口。

    ## 无限步与上下文压缩（任务模式）

    `max_steps=None` 表示不设步数上限 —— 什么时候停由数据决定：模型不再要求
    调工具（`final`），或者累计 token 撞上 `token_budget`。任务模式就走这条。

    但步数不设限会撞上另一个天花板：**每一步都要把完整历史重发一遍**，
    几十步之后必然超过模型的上下文窗口。所以「无限步」和「压缩」必须同时
    存在，缺一个另一个就在几步之后失效。

    两条压缩路径：

    1. **主动**（`compact_trigger_tokens` 非空时）：每步调模型之前，看上一次
       调用真实的 `usage.prompt_tokens` 有没有超过阈值，超了就把早期段压成
       摘要。用实测值而不是推算值，是因为「每个模型的窗口多大」那张表永远
       缺一个模型，而 `prompt_tokens` 是上游亲口说的。
    2. **被动**：上游拿 400 说输入太长时（`ContextWindowExceeded`），压一次
       再重试同一步。这是兜底 —— 阈值定低了会走到这里，阈值定高了也会。

    `max_steps` 为 `None`（默认）时不做「跑满步数后强制总结」那一轮（没有
    「跑满」这回事）；显式给了上限时仍然保留那个行为。
    """
    if max_steps is not None and max_steps < 1:
        raise ValueError(f"max_steps 必须 >= 1 或为 None，收到 {max_steps}")
    if max_compactions < 0:
        raise ValueError(f"max_compactions 必须 >= 0，收到 {max_compactions}")

    history = _ensure_system_prompt(messages, system_prompt)
    tools = registry.specs()
    steps: list[StepTrace] = []
    # 只数「连续」同参重复：模型查完工单去查设备、回头又查一次工单是正常取证，
    # 不是死循环。全程累计会把它误判成重复（`max_steps` 负责兜住来回震荡）。
    last_key: tuple[str, str] | None = None
    repeat_times = 0
    total_tokens = 0
    total_cost = 0.0
    answer_parts: list[str] = []
    # 默认值改成 `final`：`max_steps=None` 时没有「跑满步数」这个结局，
    # 唯一的正常出口就是模型不再调工具。显式给了上限并且真的跑满时，
    # 会在循环里改成 `max_steps`。
    stop_reason: StopReason = "final"
    #: 最近一次模型调用报的 `prompt_tokens`。压缩阈值就拿它比 —— 这是上游
    #: 亲口给的实测值，比自己按字符估算准得多（同样的字符数，中英文差一倍）。
    last_prompt_tokens = 0
    compactions = 0
    compact_blocked_until = 0
    step = 0

    # `max_steps=None` 就是无限步：不设 range 上界，靠 break 停下来。
    while max_steps is None or step < max_steps:
        step += 1

        # ---- 主动压缩：在发这一步的请求之前判断。
        #
        # 放在这里而不是「上一步结束之后」：判断依据是上一次调用真实的
        # prompt_tokens，它在上一步的 UsageReported 里才拿得到。
        if (
            compactions < max_compactions
            and step >= compact_blocked_until
            and needs_compaction(last_prompt_tokens, compact_trigger_tokens)
        ):
            compacted_result = await _maybe_compact(
                history,
                client=client,
                model=model,
                keep_recent=keep_recent_steps,
                step=step,
                reason="proactive",
            )
            if compacted_result is None:
                # 失败了（或没什么可压）：退避几步再试，别每步都发一次
                # 注定失败的摘要请求。
                compact_blocked_until = step + _COMPACTION_BACKOFF_STEPS
            else:
                history, compacted = compacted_result
                compactions += 1
                total_tokens += compacted.usage.total_tokens if compacted.usage else 0
                total_cost += compacted.cost_usd
                if compacted.usage is not None:
                    yield UsageReported(
                        step=step,
                        prompt_tokens=compacted.usage.prompt_tokens,
                        completion_tokens=compacted.usage.completion_tokens,
                        total_tokens=compacted.usage.total_tokens,
                        cost_usd=compacted.cost_usd,
                        model=compacted.model,
                        provider=compacted.provider,
                        cached_tokens=compacted.usage.cached_tokens,
                        latency_ms=0,
                    )
                yield ContextCompacted(
                    step=step,
                    dropped=compacted.dropped,
                    kept=compacted.kept,
                    summary_chars=len(compacted.summary),
                    summary=compacted.summary,
                    reason="proactive",
                )
                # 压完了，下一次调用的真实值还不知道。归零，别用旧值再触发一次。
                last_prompt_tokens = 0

        yield StepStarted(step=step)
        started = time.perf_counter()
        trace = StepTrace(step=step)
        steps.append(trace)

        # ---- 决策轮：**非流式**。带 tools 的流式响应里 arguments 是半截 JSON，
        # 要按 index 增量聚合才能拼出完整对象，而 W7 的决策轮根本不需要逐字输出，
        # 所以直接用非流式，一次拿全 tool_calls。这是有意识的取舍，不是偷懒。
        #
        # 超窗兜底：上游拿 400 说输入太长时，压一次历史重试同一步。
        # **只重试一次**：压完还超，说明单条消息本身就装不下（比如用户直接贴了
        # 一本书）—— 再压也是同样的结果，多试几次只是把失败延迟一倍。
        # 这时把异常抛给上层，让它按 provider_error 报给用户，比无限重试诚实。
        try:
            response = await asyncio.to_thread(
                client.complete,
                history,
                temperature=temperature,
                max_tokens=max_tokens,
                model=model,
                tools=tools,
            )
        except ContextWindowExceeded:
            if compactions >= max_compactions:
                logger.warning("第 %d 步超窗且已压缩 %d 次，不再尝试", step, compactions)
                raise
            logger.info("第 %d 步上游报输入超窗，压缩后重试", step)
            compacted_result = await _maybe_compact(
                history,
                client=client,
                model=model,
                keep_recent=keep_recent_steps,
                step=step,
                reason="overflow",
            )
            if compacted_result is None:
                # 压不动（没什么可压 / 压缩本身失败）：如实抛出去。
                # 这里**不吞**，与主动压缩不同 —— 主动压缩失败时历史还是合法的、
                # 下一步可能自己就好了；而这里是上游刚刚拒绝了这次请求，
                # 不压缩就必然再失败一次，吞掉只会让用户多等一个往返。
                raise
            history, compacted = compacted_result
            compactions += 1
            total_tokens += compacted.usage.total_tokens if compacted.usage else 0
            total_cost += compacted.cost_usd
            if compacted.usage is not None:
                yield UsageReported(
                    step=step,
                    prompt_tokens=compacted.usage.prompt_tokens,
                    completion_tokens=compacted.usage.completion_tokens,
                    total_tokens=compacted.usage.total_tokens,
                    cost_usd=compacted.cost_usd,
                    model=compacted.model,
                    provider=compacted.provider,
                    cached_tokens=compacted.usage.cached_tokens,
                    latency_ms=0,
                )
            yield ContextCompacted(
                step=step,
                dropped=compacted.dropped,
                kept=compacted.kept,
                summary_chars=len(compacted.summary),
                summary=compacted.summary,
                reason="overflow",
            )
            response = await asyncio.to_thread(
                client.complete,
                history,
                temperature=temperature,
                max_tokens=max_tokens,
                model=model,
                tools=tools,
            )
        if response.reasoning:
            # 思考链先于工具调用下发：界面上它出现在这一步的工具行上方。
            trace.reasoning = response.reasoning
            yield ThoughtLogged(step=step, text=response.reasoning)

        trace.tokens = response.usage.total_tokens
        # 下一步的压缩判断就看这个值：它是上游对「这次输入有多长」的实测回答。
        last_prompt_tokens = response.usage.prompt_tokens
        total_tokens += response.usage.total_tokens
        total_cost += response.cost_usd
        yield UsageReported(
            step=step,
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
            total_tokens=response.usage.total_tokens,
            cost_usd=response.cost_usd,
            model=response.model,
            provider=response.provider,
            cached_tokens=response.usage.cached_tokens,
            latency_ms=response.latency_ms,
        )

        # ---- 没有工具调用 = 模型给最终回答了。直接用，绝不重新生成。
        if not response.tool_calls:
            stop_reason = "final"
            trace.is_final = True
            trace.duration_ms = (time.perf_counter() - started) * 1000
            if response.content:
                answer_parts.append(response.content)
                yield TextDelta(text=response.content)
            break

        # ---- 有工具调用：先把 assistant 消息（含 tool_calls）记进历史。
        history.append(build_assistant_message(response))

        for call in response.tool_calls:
            key = (call.name, canonical_arguments(call.arguments))
            if key == last_key:
                repeat_times += 1
            else:
                last_key = key
                repeat_times = 1
            times = repeat_times
            trace.tool_calls.append(
                {"tool": call.name, "arguments": call.arguments, "call_id": call.id}
            )
            yield ToolCallRequested(
                step=step, call_id=call.id, name=call.name, arguments=call.arguments
            )

            tool_started = time.perf_counter()
            blocked = times > max_repeats
            if blocked:
                # 第 max_repeats + 1 次同参：不执行，直接回一条错误让模型换路。
                result = ToolResult(
                    ok=False,
                    error=(
                        f"已拦截：{call.name} 以完全相同的参数连续调用第 {times} 次。"
                        "请换参数、换工具，或直接用已有信息作答。"
                    ),
                    data={"tool": call.name, "blocked": True, "repeat_count": times},
                )
            else:
                # ---- 审批：**先 yield 问题帧，再 await 答复。**
                #
                # 这两行的顺序不能反。先 await 再 yield 的话审批卡永远发不出去：
                # 前端没收到问题、用户没法点、两边一起等到超时。而超时是
                # fail-closed 的（按拒绝处理），所以症状是"写操作永远失败"，
                # 排查起来完全看不出是顺序问题。
                #
                # 判断写白名单：只有 allowed-once 会往下走到 invoke。
                # 写成「除了 rejected 都放行」看起来等价，实际差在一个拼错的
                # 结局值、一个未来新增的结局、一次 None 泄漏 —— 全都变成"放行"，
                # 而这些恰恰最难被测试发现：正常路径的测试永远通过。
                outcome: ApprovalOutcome | None = None
                if approvals is not None and registry.needs_approval(call.name):
                    request_id, future = _register_approval(approvals, call.id)
                    if request_id is None:
                        # 登记失败（待审堆积），不弹卡片直接按拒绝处理。
                        outcome = "unavailable"
                    else:
                        # **try/finally 必须包住 yield**：生成器可能就在上面那行
                        # yield 处被 `aclose()`（前端收完审批帧就断开），这时
                        # `_wait_for_approval` 一次都没进去过，它里面的 finally
                        # 也救不了这张单 —— 单子会永远挂在 broker 里。
                        # 这条路径不报错、不刷日志，只有 `pending_count` 慢慢涨。
                        try:
                            yield ApprovalRequested(
                                step=step,
                                call_id=call.id,
                                request_id=request_id,
                                name=call.name,
                                preview=_approval_preview(call.arguments),
                            )
                            outcome = await _wait_for_approval(
                                approvals,
                                request_id=request_id,
                                future=future,
                                timeout_s=approval_timeout_s,
                            )
                        finally:
                            # 幂等：正常答复路径上 `_wait_for_approval` 已经撤过。
                            approvals.cancel(request_id)

                if outcome is not None and outcome != "allowed-once":
                    result = _approval_rejected_result(call.name, outcome, approval_timeout_s)
                else:
                    result = await _invoke_with_timeout(
                        registry, call.name, call.arguments, tool_timeout_s
                    )
                    # 第 2 次同参仍然执行，但结果里追加提示；第 3 次起上面已拦下，
                    # 不能再追加（拦下的错误信息本身就是完整说明）。
                    if times >= 2:
                        result = _apply_repeat_hint(result)
            result = result.model_copy(
                update={"duration_ms": (time.perf_counter() - tool_started) * 1000}
            )

            trace.observations.append(
                {
                    "tool": call.name,
                    "call_id": call.id,
                    "ok": result.ok,
                    "error": result.error,
                    "blocked": blocked,
                    "duration_ms": round(result.duration_ms, 2),
                    # 只留前 500 字：完整内容已经喂给模型了，落库再存一份会让
                    # meta 膨胀（jsonb 不是免费的，对话列表接口也要读它）。
                    "content": result.to_tool_message()[:500],
                }
            )
            yield ToolExecuted(
                step=step,
                call_id=call.id,
                name=call.name,
                ok=result.ok,
                content=result.to_tool_message()[:2000],
                error=result.error,
                duration_ms=result.duration_ms,
                blocked=blocked,
                approval=outcome,
                data=result.data,
            )
            history.append(build_tool_message(call.id, result))

        # 一步的耗时包含「模型决策 + 本步全部工具执行」，前端那一行摘要用的就是它。
        trace.duration_ms = (time.perf_counter() - started) * 1000

        if total_tokens >= token_budget:
            stop_reason = "token_budget"
            break
    else:
        # while 的条件把循环掐断了 —— 这是「跑满 max_steps」，是真正的护栏触发。
        # `max_steps=None` 时 while 只靠 break 出来，走不到这里，所以无限步
        # 永远不会有 `max_steps` 这个结局。
        stop_reason = "max_steps"

    # ---- 被护栏打断：历史里没有最终回答，补一轮「摘掉 tools」的流式总结。
    # 这是唯一该调 `client.stream()` 的地方，理由见模块 docstring。
    if stop_reason != "final":
        summary_step = len(steps) + 1
        yield StepStarted(step=summary_step)
        trace = StepTrace(step=summary_step, is_final=True)
        steps.append(trace)
        history.append({"role": "user", "content": _FORCE_SUMMARY_PROMPT})

        usage_sink: list[Any] = []
        # 造生成器不发请求（`client.stream` 是生成器函数），所以不用丢线程池。
        iterator = client.stream(
            history,
            temperature=temperature,
            max_tokens=max_tokens,
            on_usage=usage_sink.append,
            model=model,
        )
        started = time.perf_counter()
        try:
            while True:
                # 逐块拉：一次性 `to_thread(list, iterator)` 会把整条流缓冲起来，
                # 前端就看不到逐字输出了。
                chunk = await asyncio.to_thread(_next_or_none, iterator)
                if chunk is None:
                    break
                # 思考过程不进正文：Agent 这条路径的"过程"已经由工具轨迹承担，
                # 再把心里话混进 TextDelta，摘要里就会出现模型的自我嘀咕。
                if not chunk:
                    continue
                answer_parts.append(chunk)
                yield TextDelta(text=chunk)
        finally:
            await asyncio.to_thread(_close_iterator, iterator)
            trace.duration_ms = (time.perf_counter() - started) * 1000

        if usage_sink:
            stream_usage = usage_sink[-1]
            total_tokens += stream_usage.usage.total_tokens
            total_cost += stream_usage.cost_usd
            trace.tokens = stream_usage.usage.total_tokens
            yield UsageReported(
                step=summary_step,
                prompt_tokens=stream_usage.usage.prompt_tokens,
                completion_tokens=stream_usage.usage.completion_tokens,
                total_tokens=stream_usage.usage.total_tokens,
                cost_usd=stream_usage.cost_usd,
                model=stream_usage.model,
                provider=stream_usage.provider,
                cached_tokens=stream_usage.usage.cached_tokens,
                # 流式的 latency 是「首字到收尾」总时长，与非流式的单次调用语义对齐
                latency_ms=int((time.perf_counter() - started) * 1000),
            )

    yield AgentFinished(
        stop_reason=stop_reason,
        steps=tuple(steps),
        total_tokens=total_tokens,
        total_cost_usd=total_cost,
        content="".join(answer_parts),
    )


__all__ = [
    "DEFAULT_COMPACT_TRIGGER_TOKENS",
    "DEFAULT_MAX_REPEATS",
    "DEFAULT_MAX_STEPS",
    "DEFAULT_SYSTEM_PROMPT",
    "DEFAULT_TOKEN_BUDGET",
    "REPEAT_HINT",
    "AgentEvent",
    "AgentFinished",
    "ContextCompacted",
    "StepStarted",
    "StepTrace",
    "ThoughtLogged",
    "StopReason",
    "TextDelta",
    "ToolCallRequested",
    "ToolExecuted",
    "UsageReported",
    "build_assistant_message",
    "build_tool_message",
    "canonical_arguments",
    "run_agent",
]

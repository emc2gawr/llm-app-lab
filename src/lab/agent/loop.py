"""W7-M3：手写 Agent 循环（状态机 + 四道护栏）。

这个模块就是课程 D1 要求「手写 ≤150 行最小循环」的那部分，只是补齐了护栏。
刻意不引入 LangGraph / LangChain：本仓库的 `LLMClient` 已经把熔断、重试、
并发闸门、成本记账四件事组合好了，任何框架都会旁路它们；而 W7 要交付的正是
「循环怎么控制」这件事，套框架就等于把它藏起来。

## 三种停止原因，只有一种是「正常结束」

| stop_reason | 触发条件 | 有没有最终回答 |
|---|---|---|
| `final` | 模型某轮不再返回 `tool_calls` | 有，就是那轮的 `content` |
| `max_steps` | 跑满 `max_steps` 轮仍在调工具 | 靠最后一轮「摘掉 tools 强制总结」补 |
| `token_budget` | 累计 token 超过 `token_budget` | 同上 |

为什么 `final` 那一轮**不能再调一次 `client.stream()`**：模型在这一轮已经给出了
完整回答（就在 `response.content` 里）。再流式调一遍等于让模型重新生成一次，
既多花钱又多等一个往返，而且两次生成的措辞会不一样 —— 前端已经收到第一份文本，
再收到第二份就会重复。只有被护栏打断时，历史里根本没有最终回答，才必须补一轮。

## 四道护栏各自的依据

1. **`max_steps = 6`**：D5 评测里最长的一条链路是 3 步（检索 → 取上下文 → 计算），
   留一倍余量。设 20 不是「更安全」，而是让一个跑飞的循环多烧 14 轮 token。
2. **重复调用**：同 `(工具名, 规范化参数)` **连续**第 1 次正常执行，连续第 2 次
   仍执行但在结果末尾追加提示（给模型一次自我纠正的机会），连续第 3 次直接拦下
   不执行。实测模型确实会「同一个参数原样再试一次」—— 它以为自己上一轮没调到，
   所以第 2 次不能直接拦，否则它永远学不到「参数要改」。**只数连续**，不是全程
   累计：模型查完工单再去查设备、回头又查一次工单，那是正常的取证顺序，不是
   死循环；全程累计会把它误判成重复。真正「A、B、A、B」来回震荡的情况由
   `max_steps` 兜住。
3. **`token_budget = 40_000`**：`max_steps` 管的是轮数，管不了「历史膨胀」。
   工具如果返回一大团文本进历史，每一轮都要重发它。实测单轮约 900 token，
   6 轮正常在 6_000 上下；40_000 是给「工具返回了大块内容」留的兜底，不是紧预算。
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
import json
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from lab.agent.tools import ToolRegistry, ToolResult
from lab.core.client import LLMClient
from lab.providers.base import LLMResponse

#: 循环上限。依据见模块 docstring 第 1 条。
DEFAULT_MAX_STEPS: Final[int] = 6

#: 累计 token 上限（prompt + completion 都算）。依据见模块 docstring 第 3 条。
DEFAULT_TOKEN_BUDGET: Final[int] = 40_000

#: 同一 `(工具名, 参数)` 允许连续执行的次数；第 `max_repeats + 1` 次会被拦下。
DEFAULT_MAX_REPEATS: Final[int] = 2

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
    "6. 只有连续两次不同角度的检索都没有结果，才可以告诉用户库里没有这份数据。"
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

    def to_dict(self) -> dict[str, Any]:
        """转成可直接 `json.dumps` 的 dict（落 `chat_messages.meta`）。"""
        return {
            "step": self.step,
            "tool_calls": self.tool_calls,
            "observations": self.observations,
            "tokens": self.tokens,
            "duration_ms": round(self.duration_ms, 2),
            "is_final": self.is_final,
        }


# --------------------------------------------------------------------- 事件定义


@dataclass(frozen=True)
class StepStarted:
    """一轮决策开始。前端可以据此把「思考中」的计时器归零。"""

    step: int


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
class AgentFinished:
    """循环结束。`steps` 就是落库用的轨迹。"""

    stop_reason: StopReason
    steps: tuple[StepTrace, ...]
    total_tokens: int
    total_cost_usd: float
    content: str


#: 循环吐出的事件联合类型。API 层按 `isinstance` 分派成 SSE 帧。
AgentEvent = (
    StepStarted | ToolCallRequested | ToolExecuted | TextDelta | UsageReported | AgentFinished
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


async def _invoke_with_timeout(
    registry: ToolRegistry,
    name: str,
    arguments: str,
    timeout_s: float,
) -> ToolResult:
    """执行工具，超过 `timeout_s` 就放弃并返回可读错误。

    `timeout_s` 是**调用方给的默认值**；工具自己在 `ToolSpec.timeout_s` 上声明了
    上限的话，用它自己的。取法走 `registry.timeout_for()`，它对未知工具名不抛异常
    （原因见那个函数的 docstring）：模型瞎编工具名是**正常输入**，那条路径要
    走到 `invoke()` 里「没有名为 X 的工具。可用工具：…」的分支，不能在这里就炸。

    这里的 `wait_for` 是能真正取消上游的 —— `registry.invoke` 是纯
    `async def`，handler 内部没有 `to_thread`。这和 `agent_routes` 里
    「心跳不能对 `to_thread` 用 `wait_for`」是两回事，别照抄那处的结论。

    `wait_for` 会等取消落地再返回，所以如果某个 handler 捕获了
    `BaseException`（`except Exception` 抓不住 `CancelledError`，但
    `BaseException` 能），超时会静默失效。工具实现里不要那么写。
    """
    budget = registry.timeout_for(name, timeout_s)
    try:
        return await asyncio.wait_for(registry.invoke(name, arguments), timeout=budget)
    except TimeoutError:
        return _tool_timeout_result(name, budget)


# ------------------------------------------------------------------------ 主循环


async def run_agent(
    *,
    client: LLMClient,
    registry: ToolRegistry,
    messages: list[dict[str, Any]],
    model: str | None = None,
    temperature: float = 0.0,
    max_tokens: int | None = None,
    max_steps: int = DEFAULT_MAX_STEPS,
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    max_repeats: int = DEFAULT_MAX_REPEATS,
    tool_timeout_s: float = DEFAULT_TOOL_TIMEOUT_S,
    system_prompt: str | None = DEFAULT_SYSTEM_PROMPT,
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
    """
    if max_steps < 1:
        raise ValueError(f"max_steps 必须 >= 1，收到 {max_steps}")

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
    stop_reason: StopReason = "max_steps"

    for step in range(1, max_steps + 1):
        yield StepStarted(step=step)
        started = time.perf_counter()
        trace = StepTrace(step=step)
        steps.append(trace)

        # ---- 决策轮：**非流式**。带 tools 的流式响应里 arguments 是半截 JSON，
        # 要按 index 增量聚合才能拼出完整对象，而 W7 的决策轮根本不需要逐字输出，
        # 所以直接用非流式，一次拿全 tool_calls。这是有意识的取舍，不是偷懒。
        response = await asyncio.to_thread(
            client.complete,
            history,
            temperature=temperature,
            max_tokens=max_tokens,
            model=model,
            tools=tools,
        )
        trace.tokens = response.usage.total_tokens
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
            )
            history.append(build_tool_message(call.id, result))

        # 一步的耗时包含「模型决策 + 本步全部工具执行」，前端那一行摘要用的就是它。
        trace.duration_ms = (time.perf_counter() - started) * 1000

        if total_tokens >= token_budget:
            stop_reason = "token_budget"
            break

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
    "DEFAULT_MAX_REPEATS",
    "DEFAULT_MAX_STEPS",
    "DEFAULT_SYSTEM_PROMPT",
    "DEFAULT_TOKEN_BUDGET",
    "REPEAT_HINT",
    "AgentEvent",
    "AgentFinished",
    "StepStarted",
    "StepTrace",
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

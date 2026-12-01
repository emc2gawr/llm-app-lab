"""W7-M4：`POST /v1/agent/chat` —— 带工具轨迹的对话流。

为什么单独一个模块而不是扩 `main.py` 的 `chat_completions`：

1. `main.py` 已经 735 行，`/v1/chat/completions` 那段 90 行的流式分支再插一套
   Agent 分支会让它彻底读不动；
2. 两者的**流式协议不同**。`/v1/chat/completions` 只发 `choices[].delta.content`；
   Agent 还要发 `tool_call` / `tool_result` / `agent_finished` 这类自定义帧。
   混在一个端点里，前端必须靠"这次有没有带 tools 字段"来猜会不会来工具帧 ——
   猜错就是静默丢帧。分开之后**端点是能力声明**：连 `/v1/agent/chat`
   就意味着"请准备好收工具帧"。

## 为什么决策轮走非流式

带 tools 的流式响应里，`tool_calls[].function.arguments` 是**按 index 分片增量到达**
的半截 JSON：要先按 index 聚合、再拼字符串、最后才 `json.loads`。W7 的决策轮
本来就不需要逐字输出（用户看不到"模型正在想调哪个工具"），所以直接非流式、
一次拿全 —— 少一整套状态机，也少一类"流断了参数只到一半"的故障。
最终回答那一轮才流式（见 `lab.agent.loop` 模块 docstring）。

## 三道护栏在哪

`max_steps` / 重复调用拦截 / 工具异常转文本都在 `lab.agent.loop.run_agent` 里，
这个模块**不重复实现**，只负责把事件翻译成 SSE 帧。护栏放在循环里而不是路由里，
是因为它们属于 Agent 的语义而不是 HTTP 的语义：换个入口（CLI、队列消费）也该一样。

## 为什么不能复用 `main._sse_stream`

那套结构是「同步生成器 + 线程池 `next()` + `wait_for(shield(task))` 发心跳」。
Agent 这边上游是**异步生成器**，而且"慢"发生在两次 yield 之间（整整一次模型调用
或一整批工具执行），不是"取下一块慢"。更关键的是 `wait_for` 超时会**取消**被等的
协程 —— 对取一块文本无所谓（重试即可），对 Agent 就是"这一轮 token 花了、结果丢了"。
所以这里用 `create_task` + `asyncio.wait(timeout=...)` 自己实现心跳，理由写在
`_with_heartbeat` 里。

## 依赖生命周期（实测过，别凭直觉改）

`SessionDep` 是 `yield` 依赖。直觉上它会在"返回 `StreamingResponse` 之后就退出"，
那样工具在流里再查库就会撞上已关闭的 session。用两个探针实测（
`_webui_stage/ops/probe-m4-deps.py`）确认：**FastAPI 会把 yield 依赖的
退出推迟到整个流结束之后**（事件顺序 `dep-open → 生成器 yield 全部帧 → dep-close`）。
所以 `search_knowledge` / `get_chunk_context` 可以在流里安全查库。
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from lab import audit, workspace
from lab.agent import compaction
from lab.agent.approval import ApprovalBroker, pid_of
from lab.agent.loop import (
    DEFAULT_COMPACT_TRIGGER_TOKENS,
    DEFAULT_MAX_COMPACTIONS,
    DEFAULT_MAX_REPEATS,
    DEFAULT_MAX_STEPS,
    DEFAULT_TOKEN_BUDGET,
    AgentEvent,
    AgentFinished,
    ApprovalRequested,
    ContextCompacted,
    StepStarted,
    TextDelta,
    ThoughtLogged,
    ToolCallRequested,
    ToolExecuted,
    UsageReported,
    run_agent,
)
from lab.agent.tools import ToolRegistry, ToolResult, build_default_registry
from lab.api.auth import require_token
from lab.api.deps import ClientDep, UsageLedgerDep
from lab.api.errors import error_body
from lab.api.middleware import new_request_id
from lab.api.rag_deps import EmbedderDep, HybridSearcherDep, RerankerDep, SessionDep
from lab.api.schemas import ApprovalDecisionRequest, ChatCompletionRequest, UsageOut
from lab.api.sse import (
    PING_FRAME,
    chunk_payload,
    display_model,
    sse_data,
    usage_chunk_payload,
)
from lab.core.config import get_settings
from lab.core.usage import UsageLedger, UsageRecord
from lab.db.models import Chunk
from lab.rag.hybrid import DEFAULT_RRF_K, validate_mode

if TYPE_CHECKING:  # pragma: no cover - 仅类型标注用
    from lab.core.client import LLMClient
    from lab.rag.embedding.base import Embedder

#: 心跳间隔。与 `/v1/chat/completions` 同值：网关一般 60s 掐空闲连接，15s 留余量。
HEARTBEAT_INTERVAL_S = 15.0

#: `search_knowledge` 的 top_k 上界，和 `/v1/search` 的 `MAX_TOP_K` 对齐。
MAX_TOOL_TOP_K = 20

#: 拼给模型的单条片段截断长度。5 条 × 400 字已经占掉 prompt 的大头；
#: 需要细节时模型会自己用 `get_chunk_context` 去扩，不必一次塞满。
SNIPPET_CHARS = 400


def _request_id(request: Request) -> str:
    """取中间件生成的 request_id；单测直接构造 Request 时兜底新生成一个。"""
    return getattr(request.state, "request_id", None) or new_request_id()


# --------------------------------------------------------------- 审计（D 段）

#: 审计里拿哪个参数当"目标"。**只认这些白名单名字，不做通用 JSON 遍历**：
#: `write_file` 的 `content`、`run_code` 的 `code`、`edit_file` 的 `new_string`
#: 都是正文。审计的目的是"谁动了哪个文件"，不是"文件里写了什么" ——
#: 把正文抄进审计库等于在你没要求的地方多留一份数据副本。
_AUDIT_TARGET_ARGS: Final[tuple[str, ...]] = (
    "path",
    "pattern",
    "expression",
    "glob",
    "url",
    "server_id",
    "provider_id",
    "document_id",
    "conversation_id",
)


def _audit_target(name: str, arguments: str) -> str:
    """从工具入参里挑一个**标识性**的目标，挑不到就用工具名。

    解析失败直接回工具名：模型给过畸形 JSON 是正常输入（`registry` 会用
    `json_repair` 兜底），审计不该因为看不懂参数就少记一条。
    """
    try:
        parsed = json.loads(arguments) if arguments.strip() else {}
    except (json.JSONDecodeError, TypeError):
        return name
    if not isinstance(parsed, dict):
        return name
    for key in _AUDIT_TARGET_ARGS:
        value = parsed.get(key)
        if isinstance(value, str) and value.strip():
            return f"{name}: {value.strip()}"
    return name


def _audit_outcome(
    ok: bool, blocked: bool, approval: str | None
) -> Literal["ok", "denied", "failed"]:
    """把三个布尔位收敛成三态。

    `denied`（规则说不）与 `failed`（试了但坏了）必须分开：运维看到这两个词
    的反应完全不同 —— 前者去查策略/审批，后者去查 bug。
    """
    if blocked or (approval is not None and approval != "allowed-once"):
        return "denied"
    return "ok" if ok else "failed"


# --------------------------------------------------------------- RAG 工具实现


async def _search_knowledge(
    query: str,
    mode: str,
    top_k: int,
    *,
    session: Any,
    embedder: Embedder,
    hybrid_searcher: Any,
    reranker: Any,
) -> ToolResult:
    """`search_knowledge` 的注入实现：调库函数，不做内部 HTTP 自调用。

    为什么不能 `httpx.get("/v1/search")` 绕一圈：那会占掉本进程一个并发名额
    （`ConcurrencyLimiter` 默认 8）去等自己。并发一高就变成"8 个请求互相等、
    谁都不放闸"的死锁，而日志里看不出死锁，只看到一堆超时。

    这里复用 `/v1/search` 同一组依赖，所以行为天然一致：`bm25` 模式不走向量
    （省一次网络调用），其余模式先 `embed` 再检索，精排失败自动降级。
    """
    validate_mode(mode)  # 非法模式抛 ValueError，由 ToolRegistry.invoke 转成 ToolError
    resolved_top_k = max(1, min(top_k, MAX_TOOL_TOP_K))
    settings = get_settings()
    # 粗排池必须 >= 精排输出，否则重排只是在已排好的前几条里洗牌。
    pool = max(settings.rerank_candidates, resolved_top_k)
    started = time.perf_counter()

    if mode == "bm25":
        # 纯关键词模式不需要查询向量，正好能在没配 embedding 的环境里单独跑。
        raw_hits: list[Any] = list(
            await hybrid_searcher(session, [], query, top_k=pool, mode=mode, rrf_k=DEFAULT_RRF_K)
        )
    else:
        vectors = await embedder.embed([query])
        if not vectors:
            return ToolResult(ok=False, error="embedding 服务没有返回任何向量，检索失败")
        raw_hits = list(
            await hybrid_searcher(
                session, vectors[0], query, top_k=pool, mode=mode, rrf_k=DEFAULT_RRF_K
            )
        )

    outcome = await reranker(query, raw_hits, top_n=resolved_top_k)
    hits = list(outcome.hits)
    if not hits:
        return ToolResult(
            content="知识库里没有检索到相关片段。可以换个说法再查一次，或直接告诉用户没有相关资料。",
            data={"count": 0, "mode": mode},
            duration_ms=(time.perf_counter() - started) * 1000,
        )

    lines: list[str] = []
    rows: list[dict[str, Any]] = []
    for index, hit in enumerate(hits, start=1):
        lines.append(
            f"[{index}] {hit.filename} 第 {hit.page} 页\n{str(hit.content)[:SNIPPET_CHARS]}"
        )
        score = hit.rerank_score if hit.rerank_score is not None else hit.score
        rows.append(
            {
                "chunk_id": int(hit.chunk_id),
                "filename": str(hit.filename),
                "page": int(hit.page),
                "section": None if hit.section is None else str(hit.section),
                "score": round(float(score), 6),
            }
        )

    return ToolResult(
        content="\n\n".join(lines),
        data={
            "count": len(rows),
            "mode": mode,
            "applied_rerank": outcome.applied,
            # 精排静默降级必须透出来：否则"结果变差"和"精排压根没生效"分不清。
            "rerank_reason": outcome.reason,
            "hits": rows,
        },
        duration_ms=(time.perf_counter() - started) * 1000,
    )


async def _get_chunk_context(chunk_id: int, window: int, *, session: Any) -> ToolResult:
    """`get_chunk_context` 的注入实现：按 `chunk_index` 取相邻片段。

    `chunks` 表上有 `UniqueConstraint(doc_id, chunk_index)`，所以
    「同一篇文档里索引落在 [i-window, i+window] 的切片」是一条确定性的 SQL，
    不需要额外索引 —— 这正是当初把 `chunk_index` 独立成列的原因
    （`models.py:155` 的注释："既是排序依据，也是上下文扩展的依据"）。

    两次查询而不是一次 JOIN：第一次拿锚点的 `doc_id` / `chunk_index`（走主键，
    必命中一条），第二次才按区间取 —— 拆开之后"片段不存在"和"附近是空的"
    是两种不同的错误，能给模型不同的提示，而不是都回一句"查不到"。
    """
    resolved_window = max(0, min(window, 3))
    anchor = (
        await session.execute(select(Chunk.doc_id, Chunk.chunk_index).where(Chunk.id == chunk_id))
    ).first()
    if anchor is None:
        return ToolResult(ok=False, error=f"片段 {chunk_id} 不存在（可能已经重建索引）")
    doc_id = anchor[0]
    index = int(anchor[1])

    rows = (
        await session.execute(
            select(Chunk.chunk_index, Chunk.page, Chunk.content)
            .where(
                Chunk.doc_id == doc_id,
                Chunk.chunk_index >= max(0, index - resolved_window),
                Chunk.chunk_index <= index + resolved_window,
            )
            .order_by(Chunk.chunk_index)
        )
    ).all()
    if not rows:
        return ToolResult(ok=False, error=f"片段 {chunk_id} 附近没有可用内容")

    return ToolResult(
        content="\n\n".join(
            f"第 {int(page)} 页〔片段 {int(idx)}〕\n{content}" for idx, page, content in rows
        ),
        data={
            "doc_id": str(doc_id),
            "chunk_index": index,
            "window": resolved_window,
            "count": len(rows),
        },
    )


# ------------------------------------------------------------------ 心跳包装


async def _anext[T](source: AsyncIterator[T]) -> T:
    """`anext()` 的显式封装：让"结束靠异常"这件事只在这里发生。"""
    return await source.__anext__()


async def _with_heartbeat[T](
    source: AsyncIterator[T],
    *,
    interval: float = HEARTBEAT_INTERVAL_S,
) -> AsyncIterator[T | None]:
    """给异步生成器套心跳：`interval` 秒没产出就 yield 一次 `None`（哨兵）。

    **不能用 `asyncio.wait_for(anext(source), timeout)`**：`wait_for` 超时会
    **取消**被等的协程。取一段文本被取消无所谓（重试即可），但 Agent 的慢步骤是
    "正在线程池里等模型/工具返回"，取消它意味着这一轮 token 已经花掉而结果被丢掉。
    所以用 `create_task` + `asyncio.wait(timeout=...)`：

    - `asyncio.wait` 超时**不取消** task（这点和 `wait_for` 相反，也正是它唯一的用途）；
    - 超时只代表"这次没等到"，由调用方发个 ping 继续等；
    - 循环到 task 真正完成，再 `task.result()` 取结果。

    上游事件都是 dataclass，永远不会是 `None`，所以哨兵不会撞。
    """
    task: asyncio.Task[T] = asyncio.create_task(_anext(source))
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=interval)
            if not done:
                yield None
                continue
            try:
                item = task.result()
            except StopAsyncIteration:
                return
            task = asyncio.create_task(_anext(source))
            yield item
    finally:
        if not task.done():
            task.cancel()
            # 等取消落地：否则事件循环退出时会打印 "Task was destroyed but pending"。
            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                await task
        # `AsyncIterator` 协议里没有 `aclose`（只有 `AsyncGenerator` 有），
        # 所以按角色能力取：拿得到就关，拿不到就算了。和 `main._close_iterator`
        # 对同步生成器的处理保持一致。
        close = getattr(source, "aclose", None)
        if callable(close):
            await close()


# ------------------------------------------------------------------ 事件 → 帧


def _step_frame(*, request_id: str, created: int, model: str, step: int) -> dict[str, Any]:
    """`step_started`：一步开始。前端据此先把占位格子画出来。

    没有这一帧的话，长步骤期间界面上什么都不会变，用户会以为卡住了。
    """
    return {
        "type": "step_started",
        "id": request_id,
        "created": created,
        "model": model,
        "step": step,
    }


def _thinking_frame(
    *, request_id: str, created: int, model: str, step: int, text: str
) -> dict[str, Any]:
    """`thinking`：一步的思考链。

    帧里**不带步号语义**：`step` 只是「这段思考发生在第几步」，前端据此把它
    插到那一步的工具行上方；计数器、步数统计都不认这一帧。
    整段一次下发（决策轮本来就是非流式的），不做增量拼装。
    """
    return {
        "type": "thinking",
        "id": request_id,
        "created": created,
        "model": model,
        "step": step,
        "text": text,
    }


def _tool_call_frame(
    *,
    request_id: str,
    created: int,
    model: str,
    step: int,
    call_id: str,
    name: str,
    arguments: str,
) -> dict[str, Any]:
    """`tool_call`：模型请求调用某个工具。

    字段语义对齐 AG-UI 的 `ToolCallStart`（`toolCallId` / `toolCallName`），
    但保持 snake_case —— 本仓所有 JSON 都是 snake_case，为对齐外部规范混进
    camelCase 只会让前端多一层映射，收益为零。

    为什么只用单帧、不用 AG-UI 的 Start → Args 增量 → End 三帧：决策轮是非流式的，
    参数在**一次响应里就齐了**，没有增量可发；三帧是为流式拼装设计的，套上只会
    多两个空转帧。

    `arguments` 原样透传 JSON 字符串：前端要展示"模型到底传了什么"，提前 parse
    会让坏 JSON 在服务端就炸掉，而这里恰恰要让它显形（M1 已决定 provider 层
    不解析 arguments，理由同此）。
    """
    return {
        "type": "tool_call",
        "id": request_id,
        "created": created,
        "model": model,
        "step": step,
        "tool_call_id": call_id,
        "tool_name": name,
        "arguments": arguments,
    }


def _tool_result_frame(
    *,
    request_id: str,
    created: int,
    model: str,
    step: int,
    call_id: str,
    name: str,
    ok: bool,
    content: str,
    error: str | None,
    duration_ms: float,
    blocked: bool,
    approval: str | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`tool_result`：这一次工具执行的结局。

    `blocked=True` 单独标出来：被重复拦截**不是**工具执行失败，而是护栏生效。
    前端该渲染成"已拦截"的中性提示，而不是红色的失败。

    `approval` 同理，而且更重要：**"用户拒绝了"和"执行失败了"在 UI 上必须
    是两件不同的事**。前者要显示成用户自己的决定（不该是红色报错），后者才是
    问题。不带这个字段的话前端只能靠 `error` 文本猜，换个措辞就失效。

    取值 `None` 表示这个工具不需要审批；否则是四种结局之一。

    `data` 是工具自己的结构化附加信息，**不是给模型看的**（模型看的是
    `content`）。它单独一帧走这里，是因为界面需要的是数据而不是那句话：
    `todo_write` 的 `content` 是给人读的清单，而面板要拿那份数组去渲染
    状态点。没有这个字段的话前端只能去正则解析那句中文 —— 改一次措辞
    就散架。
    """
    return {
        "type": "tool_result",
        "id": request_id,
        "created": created,
        "model": model,
        "step": step,
        "tool_call_id": call_id,
        "tool_name": name,
        "ok": ok,
        "blocked": blocked,
        "content": content,
        "error": error,
        "duration_ms": round(duration_ms, 2),
        "approval": approval,
        "data": data,
    }


def _compacted_frame(
    *,
    request_id: str,
    created: int,
    model: str,
    compacted: ContextCompacted,
) -> dict[str, Any]:
    """上下文被压缩了一段的提示帧。

    前端拿它插一条分隔说明（「较早的 N 条记录已摘要」）。**不进对话历史、
    也不进 `meta.steps`**：它描述的是我们的内部动作，不是模型说过的话 ——
    和审批帧同一个理由（log-only）。模型那边看到的是历史里那条摘要消息本身。

    **但它不是纯 log-only —— `summary` 正文是数据，必须一起发出去。**
    服务端不留历史，被压掉的那几轮只有摘要这一份替代物。前端把原文过滤掉、
    却没拿到摘要，下次请求就补不回来，模型会静默失忆。所以这条帧的形状和
    `/v1/chat/completions` 的 `context_compacted` 帧刻意保持一致（前端共用
    一套解析）。

    `reason` 一起发出去：`overflow` 说明我们设的阈值偏低（撞了才压），
    排查「怎么老是压缩」时第一个要看的就是这个字段。

    记账说明：压缩那次模型调用会**单独发一个 `UsageReported` 帧**（在事件流里
    紧挨着这个事件之前），所以账本只在那边记一条 —— 这里不再记，否则同一次
    调用会被算两遍，`/admin/usage` 的 requests 会虚高。
    """
    return {
        "type": "context_compacted",
        "id": request_id,
        "created": created,
        "model": model,
        "step": compacted.step,
        "dropped": compacted.dropped,
        "kept": compacted.kept,
        "summary_chars": compacted.summary_chars,
        # 正文不可省：见 docstring 里「它不是纯 log-only」那一段。
        "summary": compacted.summary,
        "reason": compacted.reason,
    }


def _finished_frame(
    *, request_id: str, created: int, model: str, finished: AgentFinished
) -> dict[str, Any]:
    """`agent_finished`：整轮结束，带落库用的轨迹与汇总。

    轨迹放在这一帧里而不是每帧各带一份，是因为前端只需在气泡下方渲染一棵折叠树：
    拼到一半就渲染会让每次增量都重排一次 DOM。
    """
    return {
        "type": "agent_finished",
        "id": request_id,
        "created": created,
        "model": model,
        "stop_reason": finished.stop_reason,
        "steps": [step.to_dict() for step in finished.steps],
        "total_tokens": finished.total_tokens,
        "total_cost_usd": finished.total_cost_usd,
    }


def _approval_frame(
    *,
    request_id: str,
    created: int,
    model: str,
    step: int,
    call_id: str,
    approval_id: str,
    name: str,
    preview: str,
) -> dict[str, Any]:
    """`approval_request`：这个写操作要用户点头。

    帧里**只带 `tool_call_id`，不带一份可以用来执行的参数副本**（照 DSH
    `refs/approval.md:53`）。前端渲染审批卡时从已经收到的那个 `tool_call`
    帧里取参数 —— 两处各存一份就有漂移风险，而漂移的后果是「用户批准的是 A，
    执行的是 B」，这种 bug 没有任何症状，直到文件被写坏。

    字段名用 `tool_call_id` 而不是 `call_id`：和已在用的 `tool_call` /
    `tool_result` 帧保持一致，前端不必记两套名字。
    """
    return {
        "type": "approval_request",
        "id": request_id,
        "created": created,
        "model": model,
        "step": step,
        "tool_call_id": call_id,
        "approval_id": approval_id,
        "tool_name": name,
        #: 只给人看的参数摘要，**不是执行依据**。
        "preview": preview,
    }


async def _agent_sse(
    *,
    events: AsyncIterator[AgentEvent],
    request: Request,
    request_id: str,
    created: int,
    model: str,
    ledger: UsageLedger | None,
    approvals: ApprovalBroker | None = None,
    interval: float = HEARTBEAT_INTERVAL_S,
) -> AsyncIterator[str]:
    """把 `run_agent` 的事件流翻译成 SSE 帧。

    记账策略：**每次模型调用一条 `UsageRecord`**，`route` 固定 `/v1/agent/chat`。
    一个 Agent 请求会调 2–4 次模型，逐条记的好处是 `model` / `provider` /
    `latency_ms` / `cost_usd` 每一项都对得上真实调用（中途降级换了 provider
    也不会记错）。`/admin/usage` 的 `requests` 因此会大于 HTTP 请求数 —— 这是
    刻意的：账本记的本来就是**模型调用**次数，不是接口访问次数。

    注意这里没有 `yield ... in finally`：异步生成器在 `finally` 里 yield，
    会在被 `aclose()` 时抛 `RuntimeError: async generator ignored GeneratorExit`。
    收尾帧走正常路径发出，异常路径自己发完错误帧再补 `[DONE]`。
    """
    prompt_total = 0
    completion_total = 0
    usage_model = model
    finished_event: AgentFinished | None = None
    #: 本请求发出过的审批 id。收尾时要逐个撤回 —— **不能用 `cancel_all()`**，
    #: 那会把另一个并发请求正在等的审批一起拒掉，用户点「允许」也白点。
    emitted_approvals: list[str] = []
    #: `call_id -> 原始 arguments`。`ToolExecuted` 事件里**没有参数**
    #: （见 `lab.agent.loop.ToolExecuted` 的字段），而审计要知道"动了哪个文件"。
    #: 所以从更早的 `ToolCallRequested` 里存，执行完再拼回去。
    #: 只在本请求的生命周期里有效，用 dict 不设上限：一次 agent 循环的工具调用
    #: 数量本来就受 `token_budget` 约束，不会无限长。
    call_arguments: dict[str, str] = {}

    try:
        async for item in _with_heartbeat(events, interval=interval):
            # 断开检查放在最前面，对心跳和真事件一视同仁。
            #
            # 这里曾经写反过：`item is None` 分支 `continue` 掉了下面的检查，
            # 而心跳恰恰只在「长时间没产出」时出现 —— 最该被放弃的步骤反而
            # 永远检测不到断开。实测一个 1.2s 的步骤期间心跳发了 11 个，
            # is_disconnected() 只被调了 1 次（步骤返回之后）。
            if await request.is_disconnected():
                return
            if item is None:
                # 只发 SSE 注释行：客户端按规范忽略，网关却能看到字节在流动。
                yield PING_FRAME
                continue

            if isinstance(item, ApprovalRequested):
                emitted_approvals.append(item.request_id)
                # 这里记的是"问出口了"，还没答复。答复那一下另记一条
                # （见 `agent_approval` 端点），两条靠 approval_id 关联：
                # 只记一条的话，"弹了卡但没人点"和"弹了卡你点了拒绝"
                # 在审计里长得一样，而这两件事的责任人不同。
                await asyncio.to_thread(
                    audit.record,
                    "approval.request",
                    outcome="denied",
                    # 这里**不能**用 `item.preview`：它就是 arguments 截断，
                    # 会把 write_file 的 content / edit_file 的 new_string 带进来。
                    # 审计要能定位"动了什么"，不要能重建"动的具体内容" ——
                    # 能重建内容的审计库本身就是一个不该存在的副本。
                    target=_audit_target(item.name, item.preview),
                    detail=f"第 {item.step} 步要执行 {item.name}，等用户答复",
                    request_id=request_id,
                    data={"tool": item.name, "approval_id": item.request_id, "step": item.step},
                )
                yield sse_data(
                    _approval_frame(
                        request_id=request_id,
                        created=created,
                        model=model,
                        step=item.step,
                        call_id=item.call_id,
                        approval_id=item.request_id,
                        name=item.name,
                        preview=item.preview,
                    )
                )
            elif isinstance(item, StepStarted):
                yield sse_data(
                    _step_frame(request_id=request_id, created=created, model=model, step=item.step)
                )
            elif isinstance(item, ThoughtLogged):
                yield sse_data(
                    _thinking_frame(
                        request_id=request_id,
                        created=created,
                        model=model,
                        step=item.step,
                        text=item.text,
                    )
                )
            elif isinstance(item, TextDelta):
                yield sse_data(
                    chunk_payload(
                        request_id=request_id, created=created, model=model, text=item.text
                    )
                )
            elif isinstance(item, ToolCallRequested):
                call_arguments[item.call_id] = item.arguments
                yield sse_data(
                    _tool_call_frame(
                        request_id=request_id,
                        created=created,
                        model=model,
                        step=item.step,
                        call_id=item.call_id,
                        name=item.name,
                        arguments=item.arguments,
                    )
                )
            elif isinstance(item, ToolExecuted):
                # 审计与 SSE 帧用**同一个** item：两个来源写迟早会分叉成
                # 「界面显示成功、审计记成失败」，那种不一致比没有审计更糟。
                args = call_arguments.get(item.call_id, "")
                await asyncio.to_thread(
                    audit.record,
                    "tool.call",
                    outcome=_audit_outcome(item.ok, item.blocked, item.approval),
                    target=_audit_target(item.name, args),
                    # 成功时不记 content：工具返回的 content 是正文（read_file 是整个
                    # 文件、search_content 是命中行），抄进审计库等于把用户文件备份一份。
                    # 失败时的 error 要留 —— 它是"为什么失败"的唯一线索，且不含正文。
                    detail=(item.error or "")[:600],
                    request_id=request_id,
                    data={
                        "tool": item.name,
                        "step": item.step,
                        "blocked": item.blocked,
                        "approval": item.approval,
                        "duration_ms": round(item.duration_ms, 2),
                    },
                )
                # 沙箱执行单独一条：`tool.call` 说的是"模型调了个工具"，
                # 这一条说的是"这台机器上真的跑了一段代码"。查
                # "这台机器上到底执行过什么"时，后者是一条干净得多的查询
                # —— 不用在工具调用里按名字筛，也不会被"工具调了但失败"污染。
                if item.name == "run_code":
                    await asyncio.to_thread(
                        audit.record,
                        "sandbox.run",
                        outcome="denied" if item.blocked else ("ok" if item.ok else "failed"),
                        target=_audit_target(item.name, args),
                        detail=(item.error or "")[:600],
                        request_id=request_id,
                        data={
                            "step": item.step,
                            "blocked": item.blocked,
                            "approval": item.approval,
                            "duration_ms": round(item.duration_ms, 2),
                        },
                    )
                yield sse_data(
                    _tool_result_frame(
                        request_id=request_id,
                        created=created,
                        model=model,
                        step=item.step,
                        call_id=item.call_id,
                        name=item.name,
                        ok=item.ok,
                        content=item.content,
                        error=item.error,
                        duration_ms=item.duration_ms,
                        blocked=item.blocked,
                        approval=item.approval,
                        data=item.data,
                    )
                )
            elif isinstance(item, UsageReported):
                prompt_total += item.prompt_tokens
                completion_total += item.completion_tokens
                usage_model = item.model or usage_model
                if ledger is not None:
                    ledger.record(
                        UsageRecord(
                            request_id=request_id,
                            route="/v1/agent/chat",
                            model=item.model,
                            provider=item.provider,
                            prompt_tokens=item.prompt_tokens,
                            completion_tokens=item.completion_tokens,
                            cached_tokens=item.cached_tokens,
                            cost_usd=item.cost_usd,
                            latency_ms=item.latency_ms,
                        )
                    )
                yield sse_data(
                    {
                        "type": "usage",
                        "id": request_id,
                        "created": created,
                        "model": model,
                        "step": item.step,
                        "usage": UsageOut(
                            prompt_tokens=item.prompt_tokens,
                            completion_tokens=item.completion_tokens,
                            total_tokens=item.total_tokens,
                            cost_usd=item.cost_usd,
                        ).model_dump(),
                    }
                )
            elif isinstance(item, ContextCompacted):
                yield sse_data(
                    _compacted_frame(
                        request_id=request_id, created=created, model=model, compacted=item
                    )
                )
            elif isinstance(item, AgentFinished):
                finished_event = item
                yield sse_data(
                    _finished_frame(
                        request_id=request_id, created=created, model=model, finished=item
                    )
                )
    except Exception as exc:  # noqa: BLE001 - 响应头已发，只能走流内错误协议
        # 和 `/v1/chat/completions` 同一个理由：状态码早发出去了，改不了。
        yield sse_data(
            error_body(
                getattr(exc, "code", "internal_error"),
                getattr(exc, "message", str(exc)),
                getattr(exc, "detail", None),
                request_id=request_id,
            )
        )
        yield "data: [DONE]\n\n"
        return
    finally:
        # 本请求发出的审批单，到这儿还没答复的一律撤回（结局 `cancelled`）。
        # 覆盖三种收尾：正常跑完、异常、以及生成器被 `aclose()`（前端断开时
        # Starlette 会关掉它 —— 而 `run_agent` 里那个 `await future` 会因为
        # 整个 task 被取消而抛 `CancelledError`，那条路径自己在
        # `_wait_for_approval` 的 except 里撤过一张，这里是兜底）。
        #
        # 这里**不 yield**：异步生成器在 finally 里 yield 会抛
        # `RuntimeError: async generator ignored GeneratorExit`。上面那段
        # docstring 早就记了这条，别在这里破例。
        if approvals is not None:
            for approval_id in emitted_approvals:
                approvals.cancel(approval_id)

    # 收尾：先发 usage 帧再发 [DONE] —— 顺序反了客户端会提前收尾不读了。
    # 只在整轮跑完（而不是客户端断开）时发：断开时对端已经不读了。
    if finished_event is not None:
        yield sse_data(
            usage_chunk_payload(
                request_id=request_id,
                created=created,
                model=display_model(usage_model),
                usage=UsageOut(
                    prompt_tokens=prompt_total,
                    completion_tokens=completion_total,
                    total_tokens=prompt_total + completion_total,
                    cost_usd=finished_event.total_cost_usd,
                ),
            )
        )
    yield "data: [DONE]\n\n"


# ------------------------------------------------------------------- 路由注册


def register_agent_routes(app: FastAPI) -> None:
    """把 Agent 端点注册到应用上。

    独立成 `register_*_routes(app)` 而不是在 `create_app()` 里写闭包，和
    `rag_routes` / `chat_routes` / `provider_routes` 一致：`main.py` 已 735 行，
    再往里塞就没人愿意读了。
    """

    @app.post(
        "/v1/agent/approvals/{approval_id}",
        tags=["agent"],
        summary="答复一个写操作的审批请求",
        dependencies=[Depends(require_token)],
    )
    async def agent_approval(
        approval_id: str,
        payload: ApprovalDecisionRequest,
        request: Request,
    ) -> dict[str, Any]:
        """把用户的「允许一次 / 拒绝」送回那个正在等的协程。

        ## 为什么答复是独立的一个请求

        SSE 是单向的（服务端 → 客户端）。要是把答复塞进同一条流，要么得开
        双向流（浏览器 `EventSource` 不支持），要么得轮询。独立 POST 是最
        简单且可重放的方式，也顺带拿到一个天然的好处：**答复可以来自任何
        标签页**，用户开两个窗口不会互相锁死。

        ## 为什么重复答复不报错

        用户双击「允许一次」是常见操作。第二次落到这里时那个 future 已经
        被 pop 掉了，`resolve()` 返回 `False`。这时返回 **200 + `applied:
        false`** 而不是 404：对用户来说"我点了，它生效了"就是全部事实，
        报错只会让他以为自己点错了、再点一次。

        ## 但「这单不是我这个进程发的」必须报错

        `request_id` 里带着发单进程的 pid（见 `lab.agent.approval.pid_of`）。
        不等时说明**应用跑在多 worker 下**：SSE 在 A 进程、这个 POST 落到 B，
        B 的 `_pending` 里永远不会有那个 id —— 于是 `applied: false`，
        而 A 里的协程会一路等到 120 秒超时被记成「已取消」。用户看到的是
        「点了允许、转了两分钟、说操作已取消」，日志里没有任何一行指向
        worker 数。所以这里显式报 409，并把原因写进 detail。

        ## 为什么只接受两种 decision

        `cancelled` / `unavailable` 是**服务端**产生的结局（超时、断开、
        内部异常）。让客户端能指定它们，就等于让客户端把"服务端内心异常"
        伪装成"用户的选择"，审计记录会说谎。非法值直接 422。
        """
        broker: ApprovalBroker | None = getattr(request.app.state, "approval_broker", None)
        if broker is None:
            #: 没有 lifespan 的裸 app（若干老测试这么造）：说明这条路由在
            #: 当前进程里根本没有登记处，任何答复都不可能对上号。
            raise HTTPException(
                status_code=503,
                detail="审批登记处没有初始化（应用没有走正常的启动流程）。",
            )
        applied = broker.resolve(approval_id, payload.decision)
        # 无论 applied 真假都记：审计要回答的是"用户按了什么"，而不是
        # "那一次按有没有恰好落在还在等的那张单上"。重复点击会得到两条同样的
        # 记录 —— 那正是事实（他确实点了两次）。
        await asyncio.to_thread(
            audit.record,
            "approval.decide",
            outcome="ok" if payload.decision == "allowed-once" else "denied",
            target=approval_id,
            detail=(
                f"用户答复 {payload.decision}"
                if applied
                else f"用户答复 {payload.decision}，但这张单已经不在等待中"
            ),
            request_id=_request_id(request),
            data={
                "approval_id": approval_id,
                "decision": payload.decision,
                "applied": applied,
            },
        )
        if not applied:
            owner_pid = pid_of(approval_id)
            #: `None` = id 不是本模块的格式（双击/重放/手打），照旧静默 200。
            #: 等于自己 = 这一单本来就是我发的，只是已经被答复过，也静默。
            if owner_pid is not None and owner_pid != os.getpid():
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"这张审批单是进程 {owner_pid} 发的，当前进程是 {os.getpid()}。"
                        "应用跑在多 worker 下，审批答复无法跨进程送达 —— 请用单 worker "
                        "启动（lab serve 默认就是；直接跑 uvicorn 时不要带 --workers）。"
                    ),
                )
        return {"applied": applied, "approval_id": approval_id}

    @app.post(
        "/v1/agent/chat",
        tags=["agent"],
        summary="带工具调用的对话（SSE，含工具轨迹帧）",
        dependencies=[Depends(require_token)],
    )
    async def agent_chat(
        payload: ChatCompletionRequest,
        request: Request,
        client: ClientDep,
        ledger: UsageLedgerDep,
        session: SessionDep,
        embedder: EmbedderDep,
        hybrid_searcher: HybridSearcherDep,
        reranker: RerankerDep,
    ) -> StreamingResponse:
        """跑一轮带工具的对话，流式返回。

        请求体直接复用 `ChatCompletionRequest`（和 `/v1/chat/completions` 同构）：
        多一套 schema 只会让前后端在"到底哪几个字段能传"上分叉。角色仍限
        `system` / `user` / `assistant` —— `tool` 消息是循环**内部**产生的，
        客户端不该也不能伪造它们。

        响应在没有工具调用时**退化**成一个普通 OpenAI 流（只有正文 chunk），
        所以只认老协议的客户端也能用，只是看不到工具轨迹。

        `temperature` 沿用请求里的值（默认 0.7）。想让工具选择更稳定就显式传 0：
        决策轮也用同一个温度，这是单参数的取舍 —— 给决策轮和答案轮分别设温度
        需要改 `run_agent` 签名，W7 认为不值得。
        """
        return await _build_response(
            payload=payload,
            request=request,
            client=client,
            ledger=ledger,
            session=session,
            embedder=embedder,
            hybrid_searcher=hybrid_searcher,
            reranker=reranker,
        )


# ------------------------------------------------------------------ 预算档位


@dataclass(frozen=True)
class Budget:
    """一次 agent 请求最终用到的预算，全部已解析成具体值。

    存在的意义是让「解析覆盖」与「跑循环」分开：`_build_response` 里只需
    传 `budget.max_steps` 这些字段，不必在装配代码里塞三行 `or` 表达式 ——
    那种写法很容易漏掉一个（尤其后来新增旋钮时）。
    """

    max_steps: int | None
    token_budget: int
    max_repeats: int
    #: 非空 = 每步前按上次实测的 `prompt_tokens` 主动压缩。
    compact_trigger_tokens: int | None
    #: 一轮对话最多压缩几次。它是「防病态循环」的闸，不是正常任务的配额，
    #: 所以默认值跟预算与触发阈值是绑着取的（见 `compaction.DEFAULT_MAX_COMPACTIONS`）。
    max_compactions: int


def _resolve_budget(payload: ChatCompletionRequest) -> Budget:
    """那套唯一的预算，再叠上请求体里显式给了的值。

    只有一套配方：不设步数上限 + 100 万 token + 同参重复 4 次 + 每步前主动
    压缩。这四项是**一套**，因为它们互相依赖：步数放开后历史必然变长，所以
    必须同时开压缩；历史变长后单步更贵，所以预算要放宽；而「改完文件重跑
    同一条命令」正是任务里最该允许的动作，所以重复上限要放宽。只调其中一项
    都会在几步之后撞墙 —— 所以它们不是三个独立开关，是一起取值。

    没有「模式开关」：`/v1/agent/chat` 走到这里就一定是这条链路。一问一答的
    对话走 `/v1/chat/completions`，不经过 `_resolve_budget`，那边按 256k
    估算值判断要不要压缩（见 `lab.agent.compaction.DEFAULT_CHAT_CONTEXT_TOKENS`）。

    覆盖仍要处理：评测要「只跑 2 步验证护栏」、排查要「把预算压到 5 千看压缩
    触不触发」，靠改常量做不到。注意 `max_steps=None` 是**有意义的值**
    （不限步数），不能被 `or` 吃掉 —— 所以这里用 `is not None` 而不是真值
    判断。`0` 已经被 pydantic 的 `ge=1` 挡在门外，不用担心。
    """
    max_steps: int | None = DEFAULT_MAX_STEPS
    token_budget = DEFAULT_TOKEN_BUDGET
    max_repeats = DEFAULT_MAX_REPEATS
    max_compactions = DEFAULT_MAX_COMPACTIONS

    if payload.max_steps is not None:
        max_steps = payload.max_steps
    if payload.token_budget is not None:
        token_budget = payload.token_budget
    if payload.max_repeats is not None:
        max_repeats = payload.max_repeats
    if payload.max_compactions is not None:
        max_compactions = payload.max_compactions

    return Budget(
        max_steps=max_steps,
        token_budget=token_budget,
        max_repeats=max_repeats,
        compact_trigger_tokens=DEFAULT_COMPACT_TRIGGER_TOKENS,
        max_compactions=max_compactions,
    )


async def _build_response(
    *,
    payload: ChatCompletionRequest,
    request: Request,
    client: LLMClient,
    ledger: UsageLedger,
    session: Any,
    embedder: Embedder,
    hybrid_searcher: Any,
    reranker: Any,
) -> StreamingResponse:
    """装配工具 → 跑循环 → 包成 `StreamingResponse`。

    抽成独立函数是为了能被单测直接调（不必造完整的 `Request` 依赖树）。
    """
    request_id = _request_id(request)
    created = int(time.time())
    display = display_model(payload.model or client.default_model)

    # 工具注册表**每请求一份**：两个 RAG 工具要闭包捕获本次的 session 与检索依赖，
    # 做成模块级单例就会把上一个请求的 session 漏给下一个请求（连接池踩踏）。
    # 成本可忽略：7 个闭包 + 一张 dict。
    #
    # MCP 工具相反：连接是进程级的长连接（`npx` 冷启动要几秒到几十秒，每次请求重连
    # 等于每问一句话先卡十秒），所以管理器挂在 `app.state` 上、由 lifespan 起停；
    # 这里只取**当次请求的快照**。取快照而不是直接引用管理器内部的列表：请求跑的
    # 过程中管理器可能被 reload（配置变更），那会让"发给模型的 schema"与"执行时的
    # 注册表"对不上，模型可能调到一个刚被摘掉的工具。
    manager = getattr(request.app.state, "mcp_manager", None)
    mcp_specs = manager.tool_specs() if manager is not None else None

    # 工作目录同理：从设置文件读**当次请求**的值，而不是缓存一份到 `app.state`。
    # 用户改完设置期望下一个问题就生效，缓存会让「我明明改了，它还说没权限」
    # 一直持续到重启进程。读一个几十字节的 JSON 比一次模型调用便宜六个数量级。
    #
    # 配过但目录现在不在（改名/拔了移动硬盘）时仍然把 root 传下去：
    # 工具会注册，每次调用返回「请到设置页重新选择」。让工具凭空消失的话，
    # 用户看到的症状和「从来没配过」一模一样，无从排查。
    #: 审批登记处（W8-B3）。`getattr` 兜底是为了让不带 lifespan 的
    #: `TestClient(create_app())` 旧用法还能跑（没 broker 就不做审批）。
    approvals = getattr(request.app.state, "approval_broker", None)
    if approvals is None:
        approvals = ApprovalBroker()

    file_root = workspace.configured_root()
    registry: ToolRegistry = build_default_registry(
        usage_ledger=ledger,
        circuit_breaker=getattr(client, "cooldown", None),
        search_knowledge=functools.partial(
            _search_knowledge,
            session=session,
            embedder=embedder,
            hybrid_searcher=hybrid_searcher,
            reranker=reranker,
        ),
        get_chunk_context=functools.partial(_get_chunk_context, session=session),
        mcp_tools=mcp_specs,
        file_root=file_root,
    )

    budget = _resolve_budget(payload)
    events = run_agent(
        client=client,
        registry=registry,
        # `inject_context_summary` 把前端带回来的摘要插在 system 之后。
        #
        # 为什么任务模式也需要它：压缩虽然发生在下面这个循环自己持有的历史里，
        # **但前端也在同步收窄它的发送窗口** —— 收到 `context_compacted` 帧就
        # 把「已覆盖的条数」往前推，之后只发剩下的。如果这里不认 `context_summary`，
        # 那些被前端摘掉的轮次就真的没了：模型既看不到原文、也拿不到摘要，
        # 而且不会报错。症状是「任务跑完一轮之后它忘了前面在做什么」。
        # 和 `/v1/chat/completions` 走同一个函数，两条路的行为才不会分叉。
        messages=compaction.inject_context_summary(
            [message.model_dump() for message in payload.messages],
            payload.context_summary,
        ),
        model=payload.model,
        temperature=payload.temperature,
        max_tokens=payload.max_tokens,
        max_steps=budget.max_steps,
        token_budget=budget.token_budget,
        max_repeats=budget.max_repeats,
        compact_trigger_tokens=budget.compact_trigger_tokens,
        max_compactions=budget.max_compactions,
        approvals=approvals,
    )
    return StreamingResponse(
        _agent_sse(
            events=events,
            request=request,
            request_id=request_id,
            created=created,
            model=display,
            ledger=ledger,
            approvals=approvals,
        ),
        media_type="text/event-stream",
        headers={
            # 逐块转发，别让浏览器/代理缓存整条流
            "Cache-Control": "no-cache",
            # Nginx 默认缓冲响应；这个头让它边收边转（生产部署的关键）
            "X-Accel-Buffering": "no",
        },
    )


__all__ = [
    "HEARTBEAT_INTERVAL_S",
    "MAX_TOOL_TOP_K",
    "register_agent_routes",
]

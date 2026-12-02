"""`POST /v1/agent/chat` —— 带工具轨迹的对话流（SSE）。

决策轮非流式（带 tools），最终回答轮流式；`SessionDep` 的退出被 FastAPI 推迟到流结束，流内可安全查库。
"""

from __future__ import annotations

import asyncio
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
from lab.agent import agents_md, compaction, sandbox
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
from lab.api.agent_runs import AgentRun, AgentRunRegistry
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
    usage_chunk_payload,
)
from lab.core.config import get_settings
from lab.core.usage import UsageLedger, UsageRecord
from lab.db.models import Chunk
from lab.rag.hybrid import DEFAULT_RRF_K, validate_mode

if TYPE_CHECKING:  # pragma: no cover - 仅类型标注用
    from lab.core.client import LLMClient
    from lab.rag.embedding.base import Embedder

#: 心跳间隔：与 `/v1/chat/completions` 同值，网关一般 60s 掐空闲连接。
HEARTBEAT_INTERVAL_S = 15.0

#: `search_knowledge` 的 top_k 上界，和 `/v1/search` 的 `MAX_TOP_K` 对齐。
MAX_TOOL_TOP_K = 20

#: 拼给模型的单条片段截断长度；细节由模型自己用 `get_chunk_context` 扩。
SNIPPET_CHARS = 400


def _request_id(request: Request) -> str:
    """取中间件生成的 request_id；单测直接构造 Request 时兜底新生成一个。"""
    return getattr(request.state, "request_id", None) or new_request_id()


# --------------------------------------------------------------- 审计（D 段）

#: 审计只认这些白名单参数名，不做通用 JSON 遍历：`content` / `code` / `new_string`
#: 都是正文，抄进审计库等于多留一份数据副本。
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
    """从工具入参里挑一个**标识性**的目标，挑不到（含 JSON 解析失败）就用工具名。"""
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
    """把三个布尔位收敛成三态：`denied`（规则说不）与 `failed`（试了但坏了）必须分开。"""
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
    """`search_knowledge` 的注入实现：直接调库函数，不内部 HTTP 自调用。

    自调用会占掉本进程一个并发名额（`ConcurrencyLimiter` 默认 8）去等自己，高并发下即死锁，
    日志里只看得到一堆超时。依赖与 `/v1/search` 同一组：`bm25` 不走向量，精排失败自动降级。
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

    两次查询而不是一次 JOIN：先取锚点、再按区间取，这样「片段不存在」和「附近是空的」
    能回不同的错误。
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


# ------------------------------------------------------------------ 事件 → 帧


def _step_frame(*, request_id: str, created: int, model: str, step: int) -> dict[str, Any]:
    """`step_started`：一步开始，前端据此先画占位。"""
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
    """`thinking`：一步的思考链，整段一次下发（决策轮非流式）。

    `step` 只表示这段思考发生在第几步；计数器与步数统计不认这一帧。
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

    字段对齐 AG-UI 的 `ToolCallStart` 但保持 snake_case。`arguments` 原样透传 JSON 字符串，
    不提前 parse：前端要看到模型到底传了什么，坏 JSON 应当在客户端显形。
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

    `blocked` / `approval` 必须与失败分开：被拦截是护栏生效、用户拒绝是用户决定，都不该渲染成红色报错。
    `data` 是工具的结构化附加信息（给界面、不给模型），免得前端靠正则解析 `content` 文案。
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

    不进对话历史、也不进 `meta.steps`，但 `summary` 正文必须发出：服务端不留历史，前端收窄
    发送窗口后，被压掉的那几轮只剩这份替代物。压缩那次模型调用的账由紧随的 `UsageReported`
    记一条，这里不再记（否则同一次调用算两遍，`/admin/usage` 的 requests 虚高）。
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
        "summary": compacted.summary,
        "reason": compacted.reason,
    }


def _finished_frame(
    *, request_id: str, created: int, model: str, finished: AgentFinished
) -> dict[str, Any]:
    """`agent_finished`：整轮结束，带落库用的轨迹与汇总（轨迹整轮一次下发）。"""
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

    帧里只带 `tool_call_id`、不带可执行的参数副本：审批卡从已收到的 `tool_call` 帧取参数，
    两处各存一份就有「批准的是 A、执行的是 B」的漂移风险。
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


def _run_registry(request: Request) -> AgentRunRegistry:
    """取本次进程的 run 表，第一次用时补建（兼容不带 lifespan 的 `TestClient`）。"""
    registry = getattr(request.app.state, "agent_runs", None)
    if registry is None:
        registry = AgentRunRegistry()
        request.app.state.agent_runs = registry
    return registry


def _last_event_id(request: Request) -> int:
    """解析重连头的游标；非法值按 0 处理，宁可重发也不漏帧。"""
    raw = request.headers.get("last-event-id", "").strip()
    return int(raw) if raw.isdigit() else 0


async def _translate_run(
    run: AgentRun,
    events: AsyncIterator[AgentEvent],
    *,
    ledger: UsageLedger | None,
    approvals: ApprovalBroker | None,
) -> None:
    """把 `run_agent` 的事件流翻译成帧写进 run 的日志。

    记账：每次模型调用一条 `UsageRecord`（route 固定 `/v1/agent/chat`），所以 `/admin/usage`
    的 requests 会大于 HTTP 请求数。
    """
    request_id = run.request_id
    created = run.created
    model = run.model
    prompt_total = 0
    completion_total = 0
    usage_model = model
    finished_event: AgentFinished | None = None
    #: 本请求发出过的审批 id；收尾逐个撤回，`cancel_all()` 会误伤并发请求正在等的审批。
    emitted_approvals: list[str] = []
    #: `call_id -> 原始 arguments`：`ToolExecuted` 里没有参数，审计靠它定位「动了哪个文件」。
    call_arguments: dict[str, str] = {}

    def emit(frame: dict[str, Any]) -> None:
        run.publish(json.dumps(frame, ensure_ascii=False))

    try:
        async for item in events:
            if isinstance(item, ApprovalRequested):
                emitted_approvals.append(item.request_id)
                # 先记「问出口了」，答复那一下另记一条：只记一条的话「没人点」与「点了拒绝」分不开。
                await asyncio.to_thread(
                    audit.record,
                    "approval.request",
                    outcome="denied",
                    target=_audit_target(item.name, item.preview),
                    detail=f"第 {item.step} 步要执行 {item.name}，等用户答复",
                    request_id=request_id,
                    data={"tool": item.name, "approval_id": item.request_id, "step": item.step},
                )
                emit(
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
                emit(
                    _step_frame(request_id=request_id, created=created, model=model, step=item.step)
                )
            elif isinstance(item, ThoughtLogged):
                emit(
                    _thinking_frame(
                        request_id=request_id,
                        created=created,
                        model=model,
                        step=item.step,
                        text=item.text,
                    )
                )
            elif isinstance(item, TextDelta):
                emit(
                    chunk_payload(
                        request_id=request_id, created=created, model=model, text=item.text
                    )
                )
            elif isinstance(item, ToolCallRequested):
                call_arguments[item.call_id] = item.arguments
                emit(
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
                # 审计与帧用同一个 item，避免「界面成功、审计失败」的分叉。
                args = call_arguments.get(item.call_id, "")
                await asyncio.to_thread(
                    audit.record,
                    "tool.call",
                    outcome=_audit_outcome(item.ok, item.blocked, item.approval),
                    target=_audit_target(item.name, args),
                    # 成功不记 content（等于备份用户文件）；失败的 error 要留，是唯一线索。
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
                # 沙箱执行单独一条：查「这台机器上真跑过什么」时它更干净，也不被失败调用污染。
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
                emit(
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
                emit(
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
                emit(
                    _compacted_frame(
                        request_id=request_id, created=created, model=model, compacted=item
                    )
                )
            elif isinstance(item, AgentFinished):
                finished_event = item
                emit(
                    _finished_frame(
                        request_id=request_id, created=created, model=model, finished=item
                    )
                )
    except Exception as exc:  # noqa: BLE001 - 状态码早已发出，改不了，只能走流内错误协议
        emit(
            error_body(
                getattr(exc, "code", "internal_error"),
                getattr(exc, "message", str(exc)),
                getattr(exc, "detail", None),
                request_id=request_id,
            )
        )
        return
    finally:
        # 正常跑完、异常、任务被取消三种收尾都撤回本请求的单子；这里只清登记处，不写流。
        if approvals is not None:
            for approval_id in emitted_approvals:
                approvals.cancel(approval_id)

    # 先发 usage 帧再让 run 结束（顺序反了客户端会提前收尾）。
    if finished_event is not None:
        emit(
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


async def _drive_run(
    run: AgentRun,
    events: AsyncIterator[AgentEvent],
    *,
    registry: AgentRunRegistry,
    ledger: UsageLedger | None,
    approvals: ApprovalBroker | None,
) -> None:
    """run 的主体：翻译写日志；正常、异常、取消都要置完成，订阅端才收得掉。"""
    try:
        await _translate_run(run, events, ledger=ledger, approvals=approvals)
    finally:
        registry.finish(run)


async def _agent_sse(
    *,
    run: AgentRun,
    request: Request,
    last_event_id: int = 0,
    interval: float = HEARTBEAT_INTERVAL_S,
    approvals: ApprovalBroker | None = None,
) -> AsyncIterator[str]:
    """订阅一个 run：先补 `Last-Event-ID` 之后的帧再持续跟播，长时间没新帧发心跳注释。

    run 在后台跑，客户端断开不打断模型与工具；重连只补没发过的帧。
    """
    cursor = max(0, last_event_id)
    # 订阅者在等审批时算「有人看着」：这期间超时按 120s；断开后转 park，别急着判无人答复。
    if approvals is not None:
        approvals.viewer_enter(run.run_id)
    try:
        while True:
            # 断开检查放最前面：心跳分支也不能跳过，而心跳恰恰只在长时间没产出时出现。
            if await request.is_disconnected():
                return
            pending = run.events_after(cursor)
            for seq, payload in pending:
                cursor = seq
                yield f"id: {seq}\ndata: {payload}\n\n"
            # 边发边有新增：先回到循环开头重取，不能拿旧快照直接判 run 已结束。
            if pending:
                continue
            if run.done:
                yield "data: [DONE]\n\n"
                return
            await run.wait_change(interval)
            if not run.events_after(cursor):
                yield PING_FRAME
    finally:
        if approvals is not None:
            approvals.viewer_leave(run.run_id)


# ------------------------------------------------------------------- 路由注册


def register_agent_routes(app: FastAPI) -> None:
    """把 Agent 端点注册到应用上。"""

    @app.get(
        "/v1/agent/sandbox",
        tags=["agent"],
        summary="当前宿主机能提供的代码执行隔离",
        dependencies=[Depends(require_token)],
    )
    async def agent_sandbox(refresh: bool = False) -> dict[str, object]:
        """档位、边界与可用语言；`refresh=true` 会真跑一次探测（有开销，只在排障时用）。"""
        return sandbox.capability(refresh=refresh)

    @app.get(
        "/v1/agent/runs/{run_id}",
        tags=["agent"],
        summary="查询一条 Agent run 的状态",
        dependencies=[Depends(require_token)],
    )
    async def agent_run_status(run_id: str, request: Request) -> dict[str, Any]:
        """返回 `done` 与 `last_event_id`：前端可用它判断「这条 run 还值不值得重连」。"""
        run = _run_registry(request).get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="这次运行的记录已经过期")
        broker: ApprovalBroker | None = getattr(request.app.state, "approval_broker", None)
        return {
            "run_id": run.run_id,
            "request_id": run.request_id,
            "created": run.created,
            "model": run.model,
            "done": run.done,
            "last_event_id": run.last_seq,
            "viewers": 0 if broker is None else broker.viewers(run.run_id),
        }

    @app.post(
        "/v1/agent/runs/{run_id}/cancel",
        tags=["agent"],
        summary="取消一条还在跑的 Agent run",
        dependencies=[Depends(require_token)],
    )
    async def agent_run_cancel(run_id: str, request: Request) -> dict[str, Any]:
        """停模型与工具；订阅端会收到 `run_cancelled` 帧。已结束的 run 返回 `cancelled=false`。"""
        registry = _run_registry(request)
        run = registry.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="这次运行的记录已经过期")
        return {"run_id": run.run_id, "cancelled": registry.cancel(run), "done": run.done}

    @app.get(
        "/v1/agent/approvals",
        tags=["agent"],
        summary="列出所有还在等的审批请求",
        dependencies=[Depends(require_token)],
    )
    async def agent_pending_approvals(request: Request) -> dict[str, Any]:
        """列出还在等的审批单（页面刷新后用它重建卡片）。

        字段与 SSE 的 `approval_request` 帧一致，前端复用同一套解析与卡片组件。
        """
        broker: ApprovalBroker | None = getattr(request.app.state, "approval_broker", None)
        if broker is None:
            raise HTTPException(
                status_code=503,
                detail="审批登记处没有初始化（应用没有走正常的启动流程）。",
            )
        return {"items": broker.pending_items()}

    @app.get(
        "/v1/agent/approvals/{approval_id}",
        tags=["agent"],
        summary="查询一个审批请求还在不在等待中",
        dependencies=[Depends(require_token)],
    )
    async def agent_approval_status(approval_id: str, request: Request) -> dict[str, Any]:
        """只读查询：页面刷新后前端据此恢复「还有一张卡等你点」。

        已答复、已被撤回、或属于别的进程时返回 `pending=false`（200），不报 404：
        「你迟了一步」和「接口不存在」是两件需要不同处理的事。
        """
        broker: ApprovalBroker | None = getattr(request.app.state, "approval_broker", None)
        if broker is None:
            raise HTTPException(
                status_code=503,
                detail="审批登记处没有初始化（应用没有走正常的启动流程）。",
            )
        pending = broker.is_pending(approval_id)
        return {
            "approval_id": approval_id,
            "pending": pending,
            "tool_call_id": broker.owner_of(approval_id) if pending else None,
        }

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
        """把用户的「允许一次 / 拒绝」送回等待中的协程，响应 `applied`。

        重复答复返回 200 + `applied=false` 而不是 404，单子属于别的进程（多 worker）时 409；只接受
        `allowed-once` / `denied`（`cancelled` / `unavailable` 是服务端结局，客户端指定会让审计说谎）。
        """
        broker: ApprovalBroker | None = getattr(request.app.state, "approval_broker", None)
        if broker is None:
            #: 没有 lifespan 的裸 app（老测试这么造）：本进程没有登记处，答复对不上号。
            raise HTTPException(
                status_code=503,
                detail="审批登记处没有初始化（应用没有走正常的启动流程）。",
            )
        applied = broker.resolve(approval_id, payload.decision)
        # 无论 applied 真假都记：审计回答「用户按了什么」，重复点击就是两条记录。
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
            #: `None` = id 非本模块格式，等于自己 = 已答复过；两种都静默 200。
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
        """跑一轮带工具的对话，SSE 流式返回。

        请求体复用 `ChatCompletionRequest`；角色仍限 system / user / assistant，`tool` 消息由循环
        内部产生，客户端不能伪造。没有工具调用时退化成普通 OpenAI 流，老客户端也能用。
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
    """一次 agent 请求最终用到的预算（已解析成具体值）。"""

    max_steps: int | None
    token_budget: int
    max_repeats: int
    #: 非空 = 每步前按上次实测的 `prompt_tokens` 主动压缩。
    compact_trigger_tokens: int | None
    #: 一轮最多压缩几次：防病态循环的闸，不是配额；取值见 `compaction.DEFAULT_MAX_COMPACTIONS`。
    max_compactions: int


def _resolve_budget(payload: ChatCompletionRequest) -> Budget:
    """默认预算，再叠上请求体里显式给了的值。

    `max_steps=None` 是**有意义的值**（不限步数），不能被 `or` 吃掉，所以用 `is not None`。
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


def _sse_response(
    run: AgentRun,
    request: Request,
    last_event_id: int,
    approvals: ApprovalBroker | None = None,
) -> StreamingResponse:
    """把一条 run 包成 SSE 响应；新建与重连只有请求头不同。"""
    return StreamingResponse(
        _agent_sse(run=run, request=request, last_event_id=last_event_id, approvals=approvals),
        media_type="text/event-stream",
        headers={
            # 逐块转发，别让浏览器/代理缓存整条流
            "Cache-Control": "no-cache",
            # Nginx 默认缓冲响应；这个头让它边收边转（生产部署的关键）
            "X-Accel-Buffering": "no",
            # 前端重连时带回它取同一条 run；不认也无害。
            "X-Run-Id": run.run_id,
        },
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
    """装配工具注册表 → 跑循环 → 包成 `StreamingResponse`（便于单测直接调）。"""
    # 带 `X-Run-Id` 回来的是重连：接上原来的 run，从 `Last-Event-ID` 之后补帧，
    # 不新建、也不再调一次模型。
    resume_id = request.headers.get("x-run-id", "").strip()
    if resume_id:
        resumed = _run_registry(request).get(resume_id)
        if resumed is None:
            raise HTTPException(status_code=404, detail="这次运行的记录已经过期，无法续传")
        return _sse_response(
            resumed,
            request,
            _last_event_id(request),
            getattr(request.app.state, "approval_broker", None),
        )

    request_id = _request_id(request)
    created = int(time.time())
    display = display_model(payload.model or client.default_model)

    # 工具注册表每请求一份：RAG 工具要闭包捕获本次 session，做成单例会把上一个请求的
    # session 漏给下一个。MCP 相反是进程级长连接（`npx` 冷启动慢），这里只取当次快照，
    # 免得管理器 reload 后「发给模型的 schema」与「执行时的注册表」对不上。
    manager = getattr(request.app.state, "mcp_manager", None)
    mcp_specs = manager.tool_specs() if manager is not None else None

    # 工作目录每次请求现读：缓存会让用户改完设置后仍被告知没权限，直到重启进程。
    # 配过但目录已不在时仍传 root（工具会提示去设置页重选）；让工具消失的话，
    # 症状和「从来没配过」一样，无从排查。
    #: 审批登记处；`getattr` 兜底给不带 lifespan 的 `TestClient(create_app())`（没 broker 就不审批）。
    approvals = getattr(request.app.state, "approval_broker", None)
    if approvals is None:
        approvals = ApprovalBroker()
    approval_timeout_s = get_settings().agent_approval_timeout_s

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
        mcp_catalog_limit=get_settings().mcp_tool_catalog_limit,
        file_root=file_root,
    )

    budget = _resolve_budget(payload)
    #: run 表惰性兜底：同审批登记处，不带 lifespan 的 `TestClient` 也能用。
    run_registry = _run_registry(request)
    run = run_registry.create(request_id=request_id, created=created, model=display)
    messages = compaction.inject_context_summary(
        [message.model_dump() for message in payload.messages],
        payload.context_summary,
    )
    if get_settings().agent_agents_md:
        # 每次请求现读：用户改完 AGENTS.md 不用重启。指令只进 system 消息，不改变工具权限。
        messages = agents_md.inject(messages, agents_md.load_agents_md(file_root))
    events = run_agent(
        client=client,
        registry=registry,
        # 必须认 `context_summary`：前端收到 `context_compacted` 就收窄发送窗口，这里不接的话
        # 被摘掉的轮次就真没了（模型看不到原文、也拿不到摘要，且不报错）。与 chat 端点同源。
        messages=messages,
        model=payload.model,
        temperature=payload.temperature,
        max_tokens=payload.max_tokens,
        max_steps=budget.max_steps,
        token_budget=budget.token_budget,
        max_repeats=budget.max_repeats,
        compact_trigger_tokens=budget.compact_trigger_tokens,
        max_compactions=budget.max_compactions,
        approvals=approvals,
        approval_timeout_s=approval_timeout_s,
        # 审批单记下属于哪条 run：没人订阅时走 park，而不是 120s 就判无人答复。
        approval_run_id=run.run_id,
    )
    run.task = asyncio.create_task(
        _drive_run(run, events, registry=run_registry, ledger=ledger, approvals=approvals)
    )
    return _sse_response(run, request, _last_event_id(request), approvals)


__all__ = [
    "HEARTBEAT_INTERVAL_S",
    "MAX_TOOL_TOP_K",
    "register_agent_routes",
]

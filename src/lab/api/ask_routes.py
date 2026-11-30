"""W5-D4/D5：`POST /v1/ask` —— 多轮 + 检索 + 精排 + 生成 + 引用 + 拒答。

为什么单独一个模块而不是塞进 `rag_routes.py`：检索接口（`/v1/search`）是"给人看命中"，
问答接口（`/v1/ask`）是"给人看答案"。两者的响应契约、失败语义、成本结构都不同，
放一起只会让 `rag_routes.py` 继续膨胀。

一轮问答的完整顺序（D5 把前两步插在最前面）：

1. **读最近 N 轮**（`HistoryLoader`）：只在请求带 `session_id` 时查库，新会话零开销。
2. **意图分流**（规则）：寒暄/道谢直接短回，不检索、不调模型、不落库。
3. **指代改写**（小模型，条件触发）：有历史且像追问时，把「那第二点呢」补全成独立问题。
4. **检索**：`bm25` 模式不 embedding（省一次约 230ms 的网络调用）。
5. **精排**（可选）：失败自动降级，只看结果不看异常。
6. **拒答判断**：低置信就不调模型，省一次生成费用，且拒答可量化。
7. **生成 + 解析引用**：同步客户端挪到线程池。
8. **落库**：写 `conversations`（只在带 `session_id` 时）。

状态码约定：
- 200：正常作答、寒暄短回，或低置信拒答（`abstained=true` 仍是成功响应）
- 422：请求体非法（问题为空 / top_k 越界 / mode 未知 / session_id 过长）
- 502/504：上游模型失败（由 `lab.api.errors` 的全局处理器映射），**不会**伪装成拒答

已知取舍：寒暄轮**不落库**——它不带知识上下文，写进历史只会污染"最近 3 轮"的窗口。
"""

from __future__ import annotations

import functools
import time

from fastapi import Depends, FastAPI, Request
from starlette.concurrency import run_in_threadpool

from lab.api.ask_schemas import AskCitationOut, AskRequest, AskResponse
from lab.api.auth import require_token
from lab.api.deps import ClientDep, UsageLedgerDep
from lab.api.middleware import new_request_id
from lab.api.rag_deps import (
    EmbedderDep,
    HistoryLoaderDep,
    HybridSearcherDep,
    QueryRewriterDep,
    RerankerDep,
    SessionDep,
    TurnWriterDep,
)
from lab.api.rag_schemas import RerankMeta
from lab.api.schemas import UsageOut
from lab.core.config import get_settings
from lab.core.usage import UsageRecord
from lab.rag.answer import (
    ABSTAIN_ANSWER,
    abstain_reason,
    answer_from_hits,
    looks_abstained,
)
from lab.rag.conversation import citations_to_snapshot, format_history
from lab.rag.rewrite import INTENT_CHAT, classify_intent

#: 寒暄的固定短回：不进检索、不调模型。
CHAT_REPLY = "你好，我是这套知识库的问答助手。可以直接提问文档里的内容。"

#: `/v1/ask` 的 top_k 上限，必须和 `AskRequest.top_k` 的 `le` 保持一致。
MAX_ASK_TOP_K = 20


def _request_id(request: Request) -> str:
    """取中间件生成的 request_id；单测直接构造 Request 时兜底新生成一个。"""
    return getattr(request.state, "request_id", None) or new_request_id()


def _usage_out(prompt: int, completion: int, total: int, cost: float) -> UsageOut:
    """把计数打包成响应里的 `usage` 段。"""
    return UsageOut(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        cost_usd=cost,
    )


def register_ask_routes(app: FastAPI) -> None:
    """把 `/v1/ask` 挂到应用上。"""

    @app.post(
        "/v1/ask",
        response_model=AskResponse,
        tags=["rag"],
        summary="知识库问答（多轮 + 检索 + 精排 + 引用 + 拒答）",
        dependencies=[Depends(require_token)],
        responses={
            200: {"description": "作答成功；abstained=true 表示低置信拒答"},
        },
    )
    async def ask(
        payload: AskRequest,
        request: Request,
        session: SessionDep,
        embedder: EmbedderDep,
        hybrid_searcher: HybridSearcherDep,
        reranker: RerankerDep,
        client: ClientDep,
        ledger: UsageLedgerDep,
        history_loader: HistoryLoaderDep,
        turn_writer: TurnWriterDep,
        rewriter: QueryRewriterDep,
    ) -> AskResponse:
        """多轮上下文 → 改写 → 检索 → 精排 → 拒答判断 → 生成 → 落库。"""
        settings = get_settings()
        started = time.perf_counter()
        session_id = (payload.session_id or "").strip() or new_request_id()

        # 1) 读历史：只在明确带了 session_id 时才查库（新会话不付这次 IO）。
        turns = []
        if payload.session_id:
            turns = list(
                await history_loader(session, session_id, limit=settings.conversation_history_turns)
            )

        # 2) 意图分流：寒暄不进检索、不调模型。
        intent = classify_intent(payload.question)
        if intent == INTENT_CHAT:
            return AskResponse(
                question=payload.question,
                answer=CHAT_REPLY,
                abstained=False,
                reason=None,
                citations=[],
                invalid_citations=[],
                uncited=False,
                usage=_usage_out(0, 0, 0, 0.0),
                model=payload.model or "",
                provider="none",
                # 寒暄不检索，所以没有 embedding 模型可言。
                embedding_model=None,
                mode=payload.mode,
                rerank=None,
                took_ms=round((time.perf_counter() - started) * 1000, 1),
                session_id=session_id,
                turn_index=0,
                intent=intent,
                rewritten_question=None,
            )

        # 3) 指代改写：有历史才可能发生，失败自动降级成原问题。
        rewrite = None
        if turns:
            rewrite = await rewriter(payload.question, turns)
        search_question = (
            rewrite.rewritten if rewrite is not None and rewrite.applied else payload.question
        )
        history_text = format_history(turns)

        # 4) 检索：bm25 模式不需要 embedding，省一次（约 230ms）的网络调用。
        vector: list[float] = []
        if payload.mode != "bm25":
            vectors = await embedder.embed([search_question])
            vector = list(vectors[0]) if vectors else []
        else:
            vectors = []

        # 不传 top_k 就用配置里的 TOP_K（原来这里写死 5，改 .env 完全不生效）。
        resolved_top_k = (
            payload.top_k if payload.top_k is not None else min(settings.top_k, MAX_ASK_TOP_K)
        )
        pool = settings.rerank_candidates if payload.rerank else resolved_top_k
        raw = list(
            await hybrid_searcher(session, vector, search_question, top_k=pool, mode=payload.mode)
        )

        # 5) 精排（可选）：失败会自动降级成融合顺序，这里只看结果不看异常。
        outcome = None
        if payload.rerank:
            outcome = await reranker(search_question, raw, top_n=resolved_top_k)
        hits = list(outcome.hits) if outcome is not None else raw[:resolved_top_k]

        rerank_meta = (
            None
            if outcome is None
            else RerankMeta(
                applied=outcome.applied,
                model=outcome.model,
                candidates=outcome.candidates,
                took_ms=outcome.took_ms,
                tokens=outcome.tokens,
                overlap=outcome.overlap,
                reason=outcome.reason,
            )
        )

        # 6) 低置信拒答：不调模型，省一次生成费用，且拒答可量化。
        reason = abstain_reason(hits, settings.answer_distance_threshold)
        if reason is not None:
            turn_index = await turn_writer(
                session,
                session_id=session_id,
                question=payload.question,
                answer=ABSTAIN_ANSWER,
                citations=[],
                rewritten_question=search_question
                if rewrite is not None and rewrite.applied
                else None,
                abstained=True,
                intent=intent,
            )
            await session.commit()
            return AskResponse(
                question=payload.question,
                answer=ABSTAIN_ANSWER,
                abstained=True,
                reason=reason,
                citations=[],
                invalid_citations=[],
                uncited=False,
                no_evidence=False,
                usage=_usage_out(0, 0, 0, 0.0),
                model=payload.model or "",
                provider="none",
                # 拒答发生在检索之后：这次确实算了向量（bm25 除外），模型名照实回显。
                embedding_model=None if payload.mode == "bm25" else embedder.model,
                mode=payload.mode,
                rerank=rerank_meta,
                took_ms=round((time.perf_counter() - started) * 1000, 1),
                session_id=session_id,
                turn_index=turn_index,
                intent=intent,
                rewritten_question=search_question
                if rewrite is not None and rewrite.applied
                else None,
            )

        # 7) 生成：`LLMClient.complete` 是同步的，挪到线程池，别卡事件循环。
        generated = await run_in_threadpool(
            functools.partial(
                answer_from_hits,
                search_question,
                hits,
                client=client,
                settings=settings,
                history=history_text,
                model=payload.model,
            )
        )

        ledger.record(
            UsageRecord(
                request_id=_request_id(request),
                route="/v1/ask",
                model=generated.model,
                provider=generated.provider,
                prompt_tokens=generated.prompt_tokens,
                completion_tokens=generated.completion_tokens,
                cached_tokens=0,
                cost_usd=generated.cost_usd,
                latency_ms=int(round(generated.took_ms)),
            )
        )

        # 8) 落库：只 flush 的事务由这里提交，失败就和答案一起回滚。
        turn_index = await turn_writer(
            session,
            session_id=session_id,
            question=payload.question,
            answer=generated.answer,
            citations=citations_to_snapshot(generated.citations),
            rewritten_question=search_question if rewrite is not None and rewrite.applied else None,
            abstained=False,
            intent=intent,
        )
        await session.commit()

        return AskResponse(
            question=payload.question,
            answer=generated.answer,
            abstained=False,
            reason=None,
            citations=[
                AskCitationOut(
                    index=item.index,
                    chunk_id=item.chunk_id,
                    document_id=item.document_id,
                    filename=item.filename,
                    doc_type=item.doc_type,
                    page=item.page,
                    section=item.section,
                    quote=item.quote,
                    distance=item.distance,
                )
                for item in generated.citations
            ],
            invalid_citations=generated.invalid_citations,
            uncited=generated.uncited,
            # 第二拒答信号：模型自己说「没依据」。这一轮仍算作答（模型真被调了、
            # 引用也可能是真的），但下游统计拒答率时不能把它当成功作答。
            no_evidence=looks_abstained(generated.answer),
            usage=_usage_out(
                generated.prompt_tokens,
                generated.completion_tokens,
                generated.total_tokens,
                generated.cost_usd,
            ),
            model=generated.model,
            provider=generated.provider,
            embedding_model=None if payload.mode == "bm25" else embedder.model,
            mode=payload.mode,
            rerank=rerank_meta,
            took_ms=round((time.perf_counter() - started) * 1000, 1),
            session_id=session_id,
            turn_index=turn_index,
            intent=intent,
            rewritten_question=search_question if rewrite is not None and rewrite.applied else None,
        )

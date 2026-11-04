"""W5-D4：`POST /v1/ask` —— 检索 + 生成 + 引用 + 拒答。

为什么单独一个模块而不是塞进 `rag_routes.py`：检索接口（`/v1/search`）是"给人看命中"，
问答接口（`/v1/ask`）是"给人看答案"。两者的响应契约、失败语义、成本结构都不同，
放一起只会让 `rag_routes.py` 继续膨胀。

状态码约定：
- 200：正常作答，或低置信拒答（`abstained=true` 仍是成功响应）
- 422：请求体非法（问题为空 / top_k 越界 / mode 未知）
- 502/504：上游模型失败（由 `lab.api.errors` 的全局处理器映射），**不会**伪装成拒答
"""

from __future__ import annotations

import functools
import time

from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool

from lab.api.ask_schemas import AskCitationOut, AskRequest, AskResponse
from lab.api.deps import ClientDep, UsageLedgerDep
from lab.api.middleware import new_request_id
from lab.api.rag_deps import (
    EmbedderDep,
    HybridSearcherDep,
    RerankerDep,
    SessionDep,
)
from lab.api.rag_schemas import RerankMeta
from lab.api.schemas import UsageOut
from lab.core.config import get_settings
from lab.core.usage import UsageRecord
from lab.rag.answer import ABSTAIN_ANSWER, abstain_reason, answer_from_hits


def _request_id(request: Request) -> str:
    """取中间件生成的 request_id；单测直接构造 Request 时兜底新生成一个。"""
    return getattr(request.state, "request_id", None) or new_request_id()


def register_ask_routes(app: FastAPI) -> None:
    """把 `/v1/ask` 挂到应用上。"""

    @app.post(
        "/v1/ask",
        response_model=AskResponse,
        tags=["rag"],
        summary="知识库问答（检索 + 生成 + 引用 + 拒答）",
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
    ) -> AskResponse:
        """检索 → （可选）精排 → 低置信判断 → 生成 → 解析引用。"""
        settings = get_settings()
        started = time.perf_counter()

        # 1) 检索：bm25 模式不需要 embedding，省一次（约 230ms）的网络调用。
        vector: list[float] = []
        if payload.mode != "bm25":
            vectors = await embedder.embed([payload.question])
            if not vectors:
                vector = []
            else:
                vector = list(vectors[0])

        pool = settings.rerank_candidates if payload.rerank else payload.top_k
        raw = list(
            await hybrid_searcher(session, vector, payload.question, top_k=pool, mode=payload.mode)
        )

        # 2) 精排（可选）：失败会自动降级成融合顺序，这里只看结果不看异常。
        outcome = None
        if payload.rerank:
            outcome = await reranker(payload.question, raw, top_n=payload.top_k)
        hits = list(outcome.hits) if outcome is not None else raw[: payload.top_k]

        rerank_meta = (
            None
            if outcome is None
            else RerankMeta(
                applied=outcome.applied,
                candidates=outcome.candidates,
                took_ms=outcome.took_ms,
                tokens=outcome.tokens,
                overlap=outcome.overlap,
                reason=outcome.reason,
            )
        )

        # 3) 低置信拒答：不调模型，省一次生成费用，且拒答可量化。
        reason = abstain_reason(hits, settings.answer_distance_threshold)
        if reason is not None:
            return AskResponse(
                question=payload.question,
                answer=ABSTAIN_ANSWER,
                abstained=True,
                reason=reason,
                citations=[],
                invalid_citations=[],
                uncited=False,
                usage=UsageOut(
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    cost_usd=0.0,
                ),
                model=settings.llm_model,
                provider="none",
                mode=payload.mode,
                rerank=rerank_meta,
                took_ms=round((time.perf_counter() - started) * 1000, 1),
            )

        # 4) 生成：`LLMClient.complete` 是同步的，挪到线程池，别卡事件循环。
        generated = await run_in_threadpool(
            functools.partial(
                answer_from_hits,
                payload.question,
                hits,
                client=client,
                settings=settings,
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
            usage=UsageOut(
                prompt_tokens=generated.prompt_tokens,
                completion_tokens=generated.completion_tokens,
                total_tokens=generated.total_tokens,
                cost_usd=generated.cost_usd,
            ),
            model=generated.model,
            provider=generated.provider,
            mode=payload.mode,
            rerank=rerank_meta,
            took_ms=round((time.perf_counter() - started) * 1000, 1),
        )

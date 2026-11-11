"""W5-D3：`/v1/search` 的精排字段与降级契约（HTTP 层，不连库不联网）。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab.api.main import create_app
from lab.api.rag_deps import (
    get_embedder,
    get_hybrid_searcher,
    get_rag_session,
    get_reranker,
    get_searcher,
)
from lab.rag.hybrid import HybridHit
from lab.rag.rerank.pipeline import RerankOutcome
from lab.rag.search import SearchHit

_DIM = 4
_DOC = uuid.UUID("11111111-2222-3333-4444-555555555555")


class _FakeEmbedder:
    @property
    def dim(self) -> int:
        return _DIM

    @property
    def model(self) -> str:
        return "fake-embedding"

    @property
    def provider(self) -> str:
        return "local"

    @property
    def api_calls(self) -> int:
        return 1

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[0.5] * _DIM for _ in texts]


class _FakeSession:
    async def commit(self) -> None:  # pragma: no cover - 检索不提交
        return None


def _hybrid_hit(chunk_id: int, *, score: float = 0.02) -> HybridHit:
    return HybridHit(
        chunk_id=chunk_id,
        document_id=_DOC,
        filename="report.pdf",
        doc_type="pdf",
        page=chunk_id,
        section=None,
        kind="text",
        content=f"第 {chunk_id} 段正文",
        score=score,
        distance=0.4,
        vector_rank=chunk_id,
    )


class _Harness:
    """精排依赖的替身：记录调用次数，返回固定顺序 + 分数。"""

    def __init__(self, *, applied: bool = True, hits: list[HybridHit] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._applied = applied
        base_hits = hits if hits is not None else [_hybrid_hit(1), _hybrid_hit(2)]
        app = create_app()
        session = _FakeSession()
        calls = self.calls

        async def _session_override() -> AsyncIterator[_FakeSession]:
            yield session

        async def _hybrid(
            sess: object,
            vector: Sequence[float],
            text: str,
            *,
            top_k: int,
            mode: str,
            rrf_k: int = 60,
            candidates: int | None = None,
            params: object = None,
        ) -> list[HybridHit]:
            calls.append(
                {
                    "stage": "search",
                    "mode": mode,
                    "top_k": top_k,
                    "rrf_k": rrf_k,
                    "candidates": candidates,
                    "params": params,
                }
            )
            return list(base_hits)

        async def _vector(sess: object, vector: Sequence[float], *, top_k: int) -> list[SearchHit]:
            calls.append({"stage": "vector", "top_k": top_k})
            return [
                SearchHit(
                    chunk_id=hit.chunk_id,
                    document_id=_DOC,
                    filename="report.pdf",
                    doc_type="pdf",
                    page=hit.page,
                    section=None,
                    kind="text",
                    content=hit.content,
                    distance=0.4,
                )
                for hit in base_hits
            ]

        async def _reranker(query: str, hits: Sequence[Any], *, top_n: int) -> RerankOutcome[Any]:
            calls.append({"stage": "rerank", "query": query, "top_n": top_n})
            if not self._applied:
                return RerankOutcome(
                    hits=list(hits[:top_n]),
                    applied=False,
                    candidates=0,
                    took_ms=0.0,
                    tokens=0,
                    overlap=1.0,
                    reason="没有配置重排凭据（RERANK_API_KEY / EMBEDDING_API_KEY）",
                )
            # 倒序 + 挂上精排分：模拟"模型认为最后一条最相关"
            ordered = [
                replace(hit, rerank_score=0.9 - rank * 0.1)
                for rank, hit in enumerate(reversed(hits))
            ]
            return RerankOutcome(
                hits=ordered[:top_n],
                applied=True,
                candidates=len(hits),
                took_ms=123.4,
                tokens=204,
                overlap=0.5,
            )

        app.dependency_overrides[get_rag_session] = _session_override
        app.dependency_overrides[get_embedder] = lambda: _FakeEmbedder()
        app.dependency_overrides[get_hybrid_searcher] = lambda: _hybrid
        app.dependency_overrides[get_searcher] = lambda: _vector
        app.dependency_overrides[get_reranker] = lambda: _reranker
        self.client = TestClient(app)


def test_hybrid_search_reports_rerank_meta() -> None:
    harness = _Harness()

    response = harness.client.get("/v1/search", params={"q": "向量索引", "top_k": 2})

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "hybrid"
    rerank = body["rerank"]
    assert rerank["applied"] is True
    assert rerank["candidates"] == 2
    assert rerank["tokens"] == 204
    assert rerank["took_ms"] == pytest.approx(123.4)
    assert rerank["overlap"] == pytest.approx(0.5)
    # 命中里带上精排分，且顺序按模型分数（这里是倒序）
    assert [hit["chunk_id"] for hit in body["hits"]] == [2, 1]
    assert body["hits"][0]["rerank_score"] == pytest.approx(0.9)


def test_rerank_false_skips_reranker() -> None:
    harness = _Harness()

    response = harness.client.get("/v1/search", params={"q": "向量索引", "rerank": "false"})

    assert response.status_code == 200
    body = response.json()
    assert body["rerank"] is None
    assert [stage["stage"] for stage in harness.calls] == ["search"]
    assert body["hits"][0]["rerank_score"] is None


def test_degraded_rerank_is_reported_not_raised() -> None:
    harness = _Harness(applied=False)

    response = harness.client.get("/v1/search", params={"q": "向量索引"})

    assert response.status_code == 200
    rerank = response.json()["rerank"]
    assert rerank["applied"] is False
    assert "凭据" in rerank["reason"]


def test_bm25_mode_also_reranks_and_keeps_dim_zero() -> None:
    harness = _Harness()

    response = harness.client.get("/v1/search", params={"q": "货币政策", "mode": "bm25"})

    assert response.status_code == 200
    body = response.json()
    assert body["dim"] == 0
    assert body["rerank"]["applied"] is True
    stages = [stage["stage"] for stage in harness.calls]
    assert stages == ["search", "rerank"]


def test_vector_mode_passes_search_hits_through_reranker() -> None:
    harness = _Harness()

    response = harness.client.get("/v1/search", params={"q": "表格", "mode": "vector"})

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "vector"
    assert body["rerank"]["applied"] is True
    assert body["hits"][0]["distance"] == pytest.approx(0.4)


def test_rerank_pool_is_wider_than_top_k() -> None:
    """坑 1：喂给重排的池子必须是 rerank_candidates，不能只有 top_k 条。"""
    harness = _Harness()

    response = harness.client.get("/v1/search", params={"q": "向量索引", "top_k": 2})

    assert response.status_code == 200
    assert response.json()["top_k"] == 2
    assert harness.calls[0]["top_k"] == 20
    assert harness.calls[1]["top_n"] == 2

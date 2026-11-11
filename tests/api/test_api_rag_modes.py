"""W5-D2：`GET /v1/search?mode=...` 三种模式的 HTTP 契约。

单测只验"路由把 mode 传对了、响应字段齐了、纯 BM25 模式没有偷偷跑 embedding"；
RRF 的数学在 `tests/unit/test_rag_hybrid.py`，真库效果由 `scripts/hybrid_eval.py` 出数。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab.api.main import create_app
from lab.api.rag_deps import get_embedder, get_hybrid_searcher, get_rag_session, get_searcher
from lab.rag.hybrid import HybridHit
from lab.rag.search import SearchHit

_DIM = 4
_DOC = uuid.UUID("11111111-2222-3333-4444-555555555555")


class _FakeEmbedder:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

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
        return len(self.calls)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[0.5] * _DIM for _ in texts]


class _FakeSession:
    async def commit(self) -> None:  # pragma: no cover - 检索接口不提交
        return None


def _hybrid_hit(chunk_id: int, *, distance: float | None = 0.3) -> HybridHit:
    return HybridHit(
        chunk_id=chunk_id,
        document_id=_DOC,
        filename="report.pdf",
        doc_type="pdf",
        page=chunk_id,
        section=None,
        kind="text",
        content=f"第 {chunk_id} 条",
        score=1.0 / (60 + chunk_id),
        distance=distance,
        vector_rank=chunk_id if distance is not None else None,
        lexical_rank=1,
    )


class _Harness:
    """测试用的依赖替身集合（比裸 dict 好读，也不会被 mypy 当成 object）。"""

    def __init__(self, *, hybrid_hits: list[HybridHit] | None = None) -> None:
        self.seen: dict[str, Any] = {}
        self.embedder = _FakeEmbedder()
        self.hybrid_hits = hybrid_hits
        app = create_app()
        session = _FakeSession()
        seen = self.seen

        async def _session_override() -> AsyncIterator[_FakeSession]:
            yield session

        async def _vector_search(
            sess: object, vector: Sequence[float], *, top_k: int
        ) -> list[SearchHit]:
            seen["vector_top_k"] = top_k
            return [
                SearchHit(
                    chunk_id=1,
                    document_id=_DOC,
                    filename="report.pdf",
                    doc_type="pdf",
                    page=1,
                    section=None,
                    kind="text",
                    content="向量命中的正文",
                    distance=0.25,
                )
            ]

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
            seen["mode"] = mode
            seen["text"] = text
            seen["vector_len"] = len(vector)
            seen["top_k"] = top_k
            return hybrid_hits if hybrid_hits is not None else [_hybrid_hit(1)]

        app.dependency_overrides[get_rag_session] = _session_override
        app.dependency_overrides[get_embedder] = lambda: self.embedder
        app.dependency_overrides[get_searcher] = lambda: _vector_search
        app.dependency_overrides[get_hybrid_searcher] = lambda: _hybrid
        self.client = TestClient(app)


def test_default_mode_is_hybrid() -> None:
    harness = _Harness()

    response = harness.client.get("/v1/search", params={"q": "向量索引怎么建"})

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "hybrid"
    assert harness.seen["mode"] == "hybrid"
    # 混合模式仍然要过 embedding：向量通道需要它
    assert harness.embedder.calls == [["向量索引怎么建"]]
    hit = body["hits"][0]
    assert hit["matched_by"] == "both"
    assert hit["vector_rank"] == 1
    assert hit["lexical_rank"] == 1


def test_vector_mode_uses_vector_searcher() -> None:
    harness = _Harness()

    response = harness.client.get("/v1/search", params={"q": "表格", "mode": "vector"})

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "vector"
    # 纯向量模式不该走到融合那条路
    assert "mode" not in harness.seen
    # 坑 1：精排默认开 → 粗排按 rerank_candidates（20）取一池，最后才收敛到 top_k
    assert harness.seen["vector_top_k"] == 20
    hit = body["hits"][0]
    assert hit["distance"] == pytest.approx(0.25)
    assert hit["score"] == pytest.approx(0.75)
    assert hit["matched_by"] == "vector"


def test_bm25_mode_skips_embedding_call() -> None:
    harness = _Harness(hybrid_hits=[_hybrid_hit(2, distance=None)])

    response = harness.client.get("/v1/search", params={"q": "货币政策操作框架", "mode": "bm25"})

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "bm25"
    # 纯关键词模式不该花一次 embedding 调用
    assert harness.embedder.calls == []
    assert body["dim"] == 0
    assert harness.seen["mode"] == "bm25"
    assert harness.seen["text"] == "货币政策操作框架"
    assert harness.seen["vector_len"] == 0
    # 纯 BM25 命中没有余弦距离：响应里必须是 null，而不是 0
    assert body["hits"][0]["distance"] is None
    assert body["hits"][0]["matched_by"] == "bm25"


@pytest.mark.parametrize("mode", ["semantic", "HYBRID", "", "vector,bm25"])
def test_unknown_mode_is_rejected(mode: str) -> None:
    harness = _Harness()

    response = harness.client.get("/v1/search", params={"q": "x", "mode": mode})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"

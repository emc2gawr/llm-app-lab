"""W5-D2：混合检索与 RRF 融合的纯逻辑测试。

这一层全部是纯函数 / 可打桩的编排，不连数据库：
- `reciprocal_rank_fusion` 与 `_fuse` 是纯函数，直接喂构造好的命中；
- `hybrid_search` 用 `monkeypatch` 换掉两路召回，只验"该调谁、按什么模式调、池子多大"。

真库链路由 `scripts/hybrid_eval.py`（连真库跑真实语料）与 `scripts/api_smoke.sh` 覆盖。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

import lab.rag.hybrid as hybrid_mod
from lab.rag.embedding.base import EmbeddingIdentity
from lab.rag.hybrid import (
    DEFAULT_RRF_K,
    MATCHED_BOTH,
    MATCHED_LEXICAL,
    MATCHED_VECTOR,
    HybridHit,
    candidate_pool,
    hybrid_search,
    reciprocal_rank_fusion,
    validate_mode,
)
from lab.rag.lexical import BM25Params, LexicalHit
from lab.rag.search import SearchHit

_DOC = uuid.UUID("11111111-2222-3333-4444-555555555555")

# 单测不连库：这两处编排只用到 session 的透传，用占位对象 cast 一下就够
_SESSION = cast("AsyncSession", object())


def _search_hit(chunk_id: int, *, distance: float = 0.2, page: int = 3) -> SearchHit:
    return SearchHit(
        chunk_id=chunk_id,
        document_id=_DOC,
        filename="report.pdf",
        doc_type="pdf",
        page=page,
        section="第三章 > 3.2 模型",
        kind="text",
        content=f"第 {chunk_id} 条正文",
        distance=distance,
    )


def _lexical_hit(chunk_id: int, *, score: float = 5.0, page: int = 3) -> LexicalHit:
    return LexicalHit(
        chunk_id=chunk_id,
        document_id=_DOC,
        filename="report.pdf",
        doc_type="pdf",
        page=page,
        section="第三章 > 3.2 模型",
        kind="text",
        content=f"第 {chunk_id} 条正文",
        score=score,
        rank=1,
    )


def test_validate_mode_accepts_three_modes() -> None:
    assert validate_mode("vector") == "vector"
    assert validate_mode("bm25") == "bm25"
    assert validate_mode("hybrid") == "hybrid"


def test_validate_mode_rejects_unknown() -> None:
    with pytest.raises(ValueError) as exc_info:
        validate_mode("semantic")

    assert "semantic" in str(exc_info.value)
    assert "vector" in str(exc_info.value)


@pytest.mark.parametrize(("top_k", "expected"), [(5, 20), (3, 20), (10, 40), (1, 20)])
def test_candidate_pool_scales_with_top_k(top_k: int, expected: int) -> None:
    assert candidate_pool(top_k) == expected


def test_candidate_pool_rejects_non_positive() -> None:
    with pytest.raises(ValueError):
        candidate_pool(0)


def test_rrf_sums_reciprocal_ranks() -> None:
    # 两条路：向量 [1,2,3]、BM25 [3,1]
    scores = reciprocal_rank_fusion([[1, 2, 3], [3, 1]], k=60)

    assert scores[1] == pytest.approx(1 / 61 + 1 / 62)
    assert scores[2] == pytest.approx(1 / 62)
    assert scores[3] == pytest.approx(1 / 63 + 1 / 61)
    # 1 和 3 各被两路召回，2 只被一路召回 —— 融合分必然更低
    assert scores[2] < scores[1]
    assert scores[2] < scores[3]


def test_rrf_ignores_duplicates_inside_one_ranking() -> None:
    assert reciprocal_rank_fusion([[7, 7]])[7] == pytest.approx(1 / 61)


def test_rrf_rejects_non_positive_k() -> None:
    with pytest.raises(ValueError):
        reciprocal_rank_fusion([[1]], k=0)


def test_rrf_handles_empty_rankings() -> None:
    assert reciprocal_rank_fusion([]) == {}
    assert reciprocal_rank_fusion([[], []]) == {}


def test_fuse_marks_matched_by_and_keeps_vector_distance() -> None:
    fused = hybrid_mod._fuse(
        [_search_hit(1, distance=0.31), _search_hit(2, distance=0.44)],
        [_lexical_hit(1), _lexical_hit(9)],
        top_k=5,
        rrf_k=DEFAULT_RRF_K,
    )

    by_id = {hit.chunk_id: hit for hit in fused}
    assert by_id[1].matched_by == MATCHED_BOTH
    assert by_id[1].distance == pytest.approx(0.31)
    assert by_id[1].vector_rank == 1
    assert by_id[1].lexical_rank == 1
    # 只在 BM25 路出现的命中：没有余弦距离，rank 记在 lexical 上
    assert by_id[9].matched_by == MATCHED_LEXICAL
    assert by_id[9].distance is None
    assert by_id[9].vector_rank is None
    assert by_id[2].matched_by == MATCHED_VECTOR
    assert by_id[2].lexical_rank is None


def test_fuse_orders_by_rrf_score_and_truncates() -> None:
    fused = hybrid_mod._fuse(
        [_search_hit(1), _search_hit(2), _search_hit(3)],
        [_lexical_hit(3), _lexical_hit(1)],
        top_k=2,
        rrf_k=DEFAULT_RRF_K,
    )

    assert len(fused) == 2
    # 1 与 3 各被两路召回；2 只被向量召回
    assert {hit.chunk_id for hit in fused} == {1, 3}
    assert fused[0].score >= fused[1].score


def test_fuse_is_deterministic_on_ties() -> None:
    """同分时按 chunk_id 升序 —— 否则测试和调试页会随机抖动。"""
    first = hybrid_mod._fuse([_search_hit(5)], [_lexical_hit(3)], top_k=5, rrf_k=60)
    second = hybrid_mod._fuse([_search_hit(3)], [_lexical_hit(5)], top_k=5, rrf_k=60)

    assert [hit.chunk_id for hit in first] == [hit.chunk_id for hit in second]


async def test_hybrid_search_vector_mode_skips_bm25(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def _fake_search(
        session: object,
        vector: Sequence[float],
        *,
        top_k: int,
        space: EmbeddingIdentity | None = None,
    ) -> list[SearchHit]:
        calls.append(f"vector:{top_k}")
        return [_search_hit(1)]

    async def _fake_bm25(
        session: object, query: str, *, top_k: int, params: BM25Params | None = None
    ) -> list[LexicalHit]:
        calls.append("bm25")
        return []

    monkeypatch.setattr(hybrid_mod, "search_chunks", _fake_search)
    monkeypatch.setattr(hybrid_mod, "bm25_search", _fake_bm25)

    hits = await hybrid_search(_SESSION, [0.1, 0.2], "任意查询", top_k=3, mode="vector")

    assert calls == ["vector:3"]
    assert hits[0].matched_by == MATCHED_VECTOR
    assert hits[0].score == pytest.approx(0.8)


async def test_hybrid_search_bm25_mode_skips_vector(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def _fake_search(
        session: object,
        vector: Sequence[float],
        *,
        top_k: int,
        space: EmbeddingIdentity | None = None,
    ) -> list[SearchHit]:
        calls.append("vector")
        return []

    async def _fake_bm25(
        session: object, query: str, *, top_k: int, params: BM25Params | None = None
    ) -> list[LexicalHit]:
        calls.append(f"bm25:{query}:{top_k}")
        return [_lexical_hit(1, score=7.5)]

    monkeypatch.setattr(hybrid_mod, "search_chunks", _fake_search)
    monkeypatch.setattr(hybrid_mod, "bm25_search", _fake_bm25)

    hits = await hybrid_search(_SESSION, [], "货币政策", top_k=2, mode="bm25")

    assert calls == ["bm25:货币政策:2"]
    assert hits[0].matched_by == MATCHED_LEXICAL
    assert hits[0].score == pytest.approx(7.5)


async def test_hybrid_search_hybrid_mode_uses_candidate_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def _fake_search(
        session: object,
        vector: Sequence[float],
        *,
        top_k: int,
        space: EmbeddingIdentity | None = None,
    ) -> list[SearchHit]:
        calls.append(f"vector:{top_k}")
        return [_search_hit(1), _search_hit(2)]

    async def _fake_bm25(
        session: object, query: str, *, top_k: int, params: BM25Params | None = None
    ) -> list[LexicalHit]:
        calls.append(f"bm25:{top_k}")
        return [_lexical_hit(2), _lexical_hit(1)]

    monkeypatch.setattr(hybrid_mod, "search_chunks", _fake_search)
    monkeypatch.setattr(hybrid_mod, "bm25_search", _fake_bm25)

    hits = await hybrid_search(_SESSION, [0.5], "任意", top_k=5, mode="hybrid")

    # top_k=5 → 每路召回 max(4*5, 20)=20
    assert calls == ["vector:20", "bm25:20"]
    assert all(isinstance(hit, HybridHit) for hit in hits)
    assert {hit.chunk_id for hit in hits} == {1, 2}
    assert all(hit.matched_by == MATCHED_BOTH for hit in hits)


async def test_hybrid_search_rejects_bad_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError):
        await hybrid_search(_SESSION, [0.1], "任意", top_k=5, mode="semantic")


async def test_hybrid_search_rejects_non_positive_top_k() -> None:
    with pytest.raises(ValueError):
        await hybrid_search(_SESSION, [0.1], "任意", top_k=0, mode="hybrid")


async def test_hybrid_search_accepts_explicit_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def _fake_search(
        session: object,
        vector: Sequence[float],
        *,
        top_k: int,
        space: EmbeddingIdentity | None = None,
    ) -> list[SearchHit]:
        calls.append(f"vector:{top_k}")
        return [_search_hit(1)]

    async def _fake_bm25(
        session: object, query: str, *, top_k: int, params: BM25Params | None = None
    ) -> list[LexicalHit]:
        calls.append(f"bm25:{top_k}")
        return [_lexical_hit(1)]

    monkeypatch.setattr(hybrid_mod, "search_chunks", _fake_search)
    monkeypatch.setattr(hybrid_mod, "bm25_search", _fake_bm25)

    await hybrid_search(_SESSION, [0.5], "任意", top_k=5, mode="hybrid", candidates=8)

    # 显式 candidates 覆盖 max(4*top_k, 20) —— 这是 W6 扫候选池的唯一入口
    assert calls == ["vector:8", "bm25:8"]


async def test_hybrid_search_forwards_bm25_params(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[BM25Params | None] = []

    async def _fake_search(
        session: object,
        vector: Sequence[float],
        *,
        top_k: int,
        space: EmbeddingIdentity | None = None,
    ) -> list[SearchHit]:
        return [_search_hit(1)]

    async def _fake_bm25(
        session: object, query: str, *, top_k: int, params: BM25Params | None = None
    ) -> list[LexicalHit]:
        seen.append(params)
        return [_lexical_hit(1)]

    monkeypatch.setattr(hybrid_mod, "search_chunks", _fake_search)
    monkeypatch.setattr(hybrid_mod, "bm25_search", _fake_bm25)
    tuned = BM25Params(k1=2.0, b=0.3)

    await hybrid_search(_SESSION, [0.5], "任意", top_k=5, mode="hybrid", params=tuned)

    assert seen == [tuned]


async def test_hybrid_search_rejects_non_positive_candidates() -> None:
    with pytest.raises(ValueError, match="candidates"):
        await hybrid_search(_SESSION, [0.1], "任意", top_k=5, mode="hybrid", candidates=0)

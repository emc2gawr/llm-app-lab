"""W5-D3：精排管道的单测（不联网、不连库）。

要点：**降级路径和成功路径一样重要** —— 上课讲的"常见坑"是 rerank 把 P99 拖到秒级，
工程上的对策不是"重试到成功"，而是"失败就用粗排顺序，并且在响应里说清楚"。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

import pytest

from lab.core.config import Settings
from lab.rag.errors import RerankError, RerankNotConfiguredError
from lab.rag.hybrid import HybridHit
from lab.rag.rerank.pipeline import MIN_CANDIDATES, RerankOutcome, rerank_hits

_DOC = uuid.UUID("11111111-2222-3333-4444-555555555555")


def _hit(chunk_id: int) -> HybridHit:
    return HybridHit(
        chunk_id=chunk_id,
        document_id=_DOC,
        filename="report.pdf",
        doc_type="pdf",
        page=chunk_id,
        section=None,
        kind="text",
        content=f"第 {chunk_id} 段正文",
        score=1.0 / (60 + chunk_id),
        distance=0.4,
        vector_rank=chunk_id,
    )


def _hits(count: int) -> list[HybridHit]:
    return [_hit(index) for index in range(1, count + 1)]


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "LLM_API_KEY": "sk-test-hermetic",
        "EMBEDDING_API_KEY": None,
        "OCR_API_KEY": None,
        "RERANK_API_KEY": None,
    }
    base.update(overrides)
    return Settings.model_validate(base)


class _FakeClient:
    """假的重排客户端：按预设的下标顺序返回分数。"""

    def __init__(
        self,
        order: Sequence[int],
        *,
        tokens: int = 42,
        error: Exception | None = None,
    ) -> None:
        self._order = list(order)
        self._error = error
        self.calls = 0
        self.tokens = 0
        self._per_call_tokens = tokens
        self.seen_documents: list[str] = []

    @property
    def model(self) -> str:
        return "fake-rerank"

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
    ) -> list[tuple[int, float]]:
        self.calls += 1
        self.seen_documents = list(documents)
        if self._error is not None:
            raise self._error
        self.tokens += self._per_call_tokens
        # 分数随给定顺序递减，方便断言"排序真的按模型给的分数来"
        ranked = [(index, 1.0 - position * 0.1) for position, index in enumerate(self._order)]
        return ranked if top_n is None else ranked[:top_n]


async def test_reorders_by_model_score_and_sets_rerank_score() -> None:
    hits = _hits(3)
    client = _FakeClient(order=[2, 0, 1])  # 第 3 条最相关

    outcome = await rerank_hits("问题", hits, top_n=3, client=client, settings=_settings())

    assert outcome.applied is True
    assert [hit.chunk_id for hit in outcome.hits] == [3, 1, 2]
    assert [hit.rerank_score for hit in outcome.hits] == [1.0, 0.9, pytest.approx(0.8)]
    assert outcome.candidates == 3
    assert outcome.tokens == 42
    assert outcome.reason is None


async def test_truncates_to_top_n() -> None:
    outcome = await rerank_hits(
        "问题", _hits(10), top_n=2, client=_FakeClient(order=list(range(10))), settings=_settings()
    )

    assert [hit.chunk_id for hit in outcome.hits] == [1, 2]
    assert outcome.applied is True


async def test_caps_candidates_before_calling_client() -> None:
    client = _FakeClient(order=[0])

    outcome = await rerank_hits(
        "问题",
        _hits(50),
        top_n=3,
        candidates=5,
        client=client,
        settings=_settings(),
    )

    assert outcome.candidates == 5
    assert len(client.seen_documents) == 5
    assert client.seen_documents[0] == "第 1 段正文"


async def test_overlap_counts_hits_that_stay_in_top_n() -> None:
    # 原 top3 = [1,2,3]；重排后取前 3 名 = [3,1,9]，其中 3 与 1 属于原 top3
    outcome = await rerank_hits(
        "问题",
        _hits(9),
        top_n=3,
        client=_FakeClient(order=[2, 0, 8]),
        settings=_settings(),
    )

    assert [hit.chunk_id for hit in outcome.hits] == [3, 1, 9]
    assert outcome.overlap == pytest.approx(2 / 3, abs=1e-4)


async def test_disabled_by_settings_skips_client() -> None:
    client = _FakeClient(order=[0])

    outcome = await rerank_hits(
        "问题",
        _hits(3),
        top_n=2,
        client=client,
        settings=_settings(RERANK_ENABLED=False),
    )

    assert outcome.applied is False
    assert client.calls == 0
    assert outcome.reason is not None and "RERANK_ENABLED" in outcome.reason
    assert [hit.chunk_id for hit in outcome.hits] == [1, 2]


async def test_single_hit_is_not_reranked() -> None:
    client = _FakeClient(order=[0])

    outcome = await rerank_hits("问题", _hits(1), top_n=1, client=client, settings=_settings())

    assert outcome.applied is False
    assert client.calls == 0
    assert outcome.reason is not None and str(MIN_CANDIDATES) in outcome.reason


async def test_missing_credentials_degrades() -> None:
    client = _FakeClient(order=[0], error=RerankNotConfiguredError("没有 key"))

    outcome = await rerank_hits("问题", _hits(3), top_n=2, client=client, settings=_settings())

    assert outcome.applied is False
    assert outcome.reason is not None and "凭据" in outcome.reason


async def test_service_error_degrades_with_reason() -> None:
    client = _FakeClient(order=[0], error=RerankError("重排服务返回 HTTP 503"))

    outcome = await rerank_hits("问题", _hits(3), top_n=2, client=client, settings=_settings())

    assert outcome.applied is False
    assert outcome.reason is not None and "503" in outcome.reason
    # 降级后仍是原顺序，不是空结果
    assert [hit.chunk_id for hit in outcome.hits] == [1, 2]


async def test_empty_model_response_degrades() -> None:
    outcome = await rerank_hits(
        "问题", _hits(3), top_n=2, client=_FakeClient(order=[]), settings=_settings()
    )

    assert outcome.applied is False
    assert outcome.reason is not None


async def test_out_of_range_index_is_ignored() -> None:
    client = _FakeClient(order=[99, 1])

    outcome = await rerank_hits("问题", _hits(3), top_n=2, client=client, settings=_settings())

    assert [hit.chunk_id for hit in outcome.hits] == [2]


async def test_top_n_must_be_positive() -> None:
    with pytest.raises(ValueError, match="top_n"):
        await rerank_hits("问题", _hits(3), top_n=0, client=_FakeClient(order=[0]))


async def test_outcome_is_generic_over_hit_type() -> None:
    """`SearchHit` 也能精排（vector 模式），这里是类型层面的冒烟。"""
    outcome: RerankOutcome[HybridHit] = await rerank_hits(
        "问题", _hits(2), top_n=2, client=_FakeClient(order=[1, 0]), settings=_settings()
    )

    assert isinstance(outcome.hits[0], HybridHit)

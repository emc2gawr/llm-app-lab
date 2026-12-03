"""BM25 打分公式 + 查询编排（假 session，不连库）。

公式部分用"能写出算式的输入"，避免"跑一下看结果对不对"这种没法复核的测试；
查询部分只验证三件事：顺序与字段、没有词条时不查库、参数校验。
"""

from __future__ import annotations

import math
import uuid
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from lab.rag.lexical.bm25 import (
    BM25Params,
    bm25_score,
    bm25_search,
    inverse_document_frequency,
)

_DOC_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakeSession:
    """按调用顺序喂结果的假 session：2 次 scalar + 至多 4 次 execute。"""

    def __init__(self, *, scalars: list[Any], results: list[list[tuple[Any, ...]]]) -> None:
        self._scalars = list(scalars)
        self._results = list(results)
        self.calls = 0

    async def scalar(self, statement: Any) -> Any:
        self.calls += 1
        return self._scalars.pop(0)

    async def execute(self, statement: Any) -> _Result:
        self.calls += 1
        return _Result(self._results.pop(0))


def _as_session(fake: _FakeSession) -> AsyncSession:
    return cast("AsyncSession", fake)


# ---------------------------------------------------------------------------
# 公式
# ---------------------------------------------------------------------------


def test_idf_is_positive_and_decreasing() -> None:
    rare = inverse_document_frequency(1000, 1)
    common = inverse_document_frequency(1000, 900)

    assert rare > common > 0.0
    # 稀有词的 IDF 应该显著更大：这是 BM25 把"罕见词"当强信号的机制。
    assert rare > 5 * common


def test_idf_of_absent_term_is_zero() -> None:
    assert inverse_document_frequency(1000, 0) == 0.0


def test_score_is_idf_when_length_matches_average() -> None:
    # dl == avgdl 时长度归一项等于 1，tf=1 时公式退化成 idf——公式写错这条就会红。
    params = BM25Params(k1=1.2, b=0.75)
    assert bm25_score(1, 10, 10.0, 2.0, params) == pytest.approx(2.0)


def test_longer_document_scores_lower() -> None:
    params = BM25Params()
    short = bm25_score(2, 10, 100.0, 1.5, params)
    long = bm25_score(2, 300, 100.0, 1.5, params)

    assert short > long > 0.0


def test_term_frequency_saturates() -> None:
    params = BM25Params()
    once = bm25_score(1, 10, 10.0, 1.0, params)
    five_times = bm25_score(5, 10, 10.0, 1.0, params)

    # 词频翻 5 倍，分数涨不到 5 倍——中间隔着 k1 的饱和项。
    assert five_times > once
    assert five_times < 5 * once


def test_zero_inputs_score_zero() -> None:
    params = BM25Params()
    assert bm25_score(0, 10, 10.0, 1.0, params) == 0.0
    assert bm25_score(1, 0, 10.0, 1.0, params) == 0.0
    assert bm25_score(1, 10, 0.0, 1.0, params) == 0.0


def test_params_are_validated() -> None:
    with pytest.raises(ValueError, match="k1"):
        BM25Params(k1=0)
    with pytest.raises(ValueError, match="b"):
        BM25Params(b=1.5)


# ---------------------------------------------------------------------------
# 查询编排
# ---------------------------------------------------------------------------


def _expected_score(tf: int, dl: int, avgdl: float, idf: float) -> float:
    params = BM25Params()
    norm = 1.0 - params.b + params.b * dl / avgdl
    return idf * tf * (params.k1 + 1.0) / (tf + params.k1 * norm)


async def test_search_scores_orders_and_loads_provenance() -> None:
    fake = _FakeSession(
        scalars=[2, 10.0],
        results=[
            # df：流动 出现于 1 个切片（N=2），动性 出现于 2 个切片
            [("流动", 1), ("动性", 2)],
            # 候选 (chunk_id, term, tf)
            [(1, "流动", 2), (1, "动性", 1), (2, "流动", 1)],
            # 长度 (chunk_id, token_count)
            [(1, 10), (2, 10)],
            # 明细：(id, doc_id, filename, doc_type, page, section, kind, content)
            [
                (1, _DOC_ID, "a.pdf", "pdf", 3, 9, "第二章", "text", "流动性投放的原文"),
                (2, _DOC_ID, "a.pdf", "pdf", 4, 0, None, "text", "另一段"),
            ],
        ],
    )

    hits = await bm25_search(_as_session(fake), "流动性", top_k=5)

    assert [hit.chunk_id for hit in hits] == [1, 2]
    assert [hit.rank for hit in hits] == [1, 2]

    idf_flow = math.log(1 + (2 - 1 + 0.5) / (1 + 0.5))
    idf_dong = math.log(1 + (2 - 2 + 0.5) / (2 + 0.5))
    expected_top = _expected_score(2, 10, 10.0, idf_flow) + _expected_score(1, 10, 10.0, idf_dong)
    assert hits[0].score == pytest.approx(expected_top, rel=1e-6)

    assert hits[0].filename == "a.pdf"
    assert hits[0].chunk_index == 9
    assert hits[0].section == "第二章"
    assert hits[1].section is None
    assert hits[0].kind == "text"
    assert hits[0].document_id == _DOC_ID


async def test_search_returns_empty_when_no_term_is_known() -> None:
    fake = _FakeSession(scalars=[2, 10.0], results=[[]])

    hits = await bm25_search(_as_session(fake), "完全不存在的词汇", top_k=5)

    assert hits == []
    # 语料统计 2 次 + df 1 次，没有再去捞候选集。
    assert fake.calls == 3


async def test_search_returns_empty_on_empty_corpus() -> None:
    fake = _FakeSession(scalars=[0, 0.0], results=[])

    hits = await bm25_search(_as_session(fake), "流动性", top_k=5)

    assert hits == []
    assert fake.calls == 2


async def test_search_skips_punctuation_only_query() -> None:
    fake = _FakeSession(scalars=[], results=[])

    hits = await bm25_search(_as_session(fake), "，。！？", top_k=5)

    assert hits == []
    assert fake.calls == 0


async def test_search_rejects_non_positive_top_k() -> None:
    fake = _FakeSession(scalars=[], results=[])

    with pytest.raises(ValueError, match="top_k"):
        await bm25_search(_as_session(fake), "流动性", top_k=0)

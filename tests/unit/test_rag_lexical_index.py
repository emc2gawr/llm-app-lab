"""词频写入：payload 形状、分批、参数校验。

`store_terms()` 是"切片 → 词频行"的唯一入口，写错的话 BM25 会一路 0 命中，
而且不报错（表里有行、但 term 与查询词对不上）。所以至少要把"形状"钉死。
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from lab.rag.lexical.index import store_terms, term_rows


class _FakeSession:
    def __init__(self) -> None:
        self.batches: list[list[dict[str, Any]]] = []

    async def execute(self, statement: Any, params: Any) -> None:
        self.batches.append([dict(row) for row in params])


def _as_session(fake: _FakeSession) -> AsyncSession:
    return cast("AsyncSession", fake)


def test_term_rows_shape() -> None:
    assert term_rows(7, "流动性") == [
        {"chunk_id": 7, "term": "流动", "tf": 1},
        {"chunk_id": 7, "term": "动性", "tf": 1},
    ]


def test_term_rows_keeps_term_frequency() -> None:
    # "流动性"（3 字）只有 2 个 bigram；两遍 → 两个词条各出现 2 次。
    rows = term_rows(1, "流动性 流动性")
    assert {row["term"]: row["tf"] for row in rows} == {"流动": 2, "动性": 2}


def test_term_rows_of_empty_text_is_empty() -> None:
    assert term_rows(1, "") == []


async def test_store_terms_batches() -> None:
    fake = _FakeSession()

    written = await store_terms(
        _as_session(fake),
        [(1, "流动性"), (2, "ab cd")],
        batch_size=2,
    )

    # 4 行按 2 行一批 → 2 批
    assert written == 4
    assert len(fake.batches) == 2
    assert all(len(batch) <= 2 for batch in fake.batches)
    assert [row["chunk_id"] for row in fake.batches[0]] == [1, 1]


async def test_store_terms_rejects_non_positive_batch_size() -> None:
    fake = _FakeSession()

    with pytest.raises(ValueError, match="batch_size"):
        await store_terms(_as_session(fake), [(1, "流动性")], batch_size=0)

    assert fake.batches == []

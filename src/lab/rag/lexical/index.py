"""把切片的词频写进 `chunk_terms`。
用 `(chunk_id, term) → tf` 词频表而不是 tsvector：读得出原始 tf，SQL 聚合 df 与候选集，打分留在应用层。
写入口径必须与 `tokenizer.tokenize()` 完全一致，否则召回率为零。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import insert

from lab.db.models import ChunkTerm
from lab.rag.lexical.tokenizer import term_frequencies

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

#: 一次 executemany 塞多少行：分批写压住峰值内存，单批 5000 行本地约 20ms。
DEFAULT_BATCH_SIZE = 5000


def term_rows(chunk_id: int, content: str) -> list[dict[str, int | str]]:
    """一个切片 → 若干行 `(chunk_id, term, tf)`。纯函数，方便单测。"""
    return [
        {"chunk_id": chunk_id, "term": term, "tf": tf}
        for term, tf in term_frequencies(content).items()
    ]


async def store_terms(
    session: AsyncSession,
    chunks: Sequence[tuple[int, str]],
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> int:
    """批量写词频，返回写入的行数。

    调用前提：`chunks` 里的 chunk_id 已拿到（`flush()` 之后）；本函数不 commit，事务边界归调用方。
    """
    if batch_size <= 0:
        raise ValueError(f"batch_size 必须是正数，收到 {batch_size}")

    rows: list[dict[str, int | str]] = []
    for chunk_id, content in chunks:
        rows.extend(term_rows(chunk_id, content))

    total = 0
    for start in range(0, len(rows), batch_size):
        batch = rows[start : start + batch_size]
        await session.execute(insert(ChunkTerm), batch)
        total += len(batch)
    return total

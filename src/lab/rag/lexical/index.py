"""把切片的词频写进 `chunk_terms`。

为什么是"词频表"而不是 `chunks.tsv`：
- `tsvector` 里存的是规范化后的词位，读不出原始 tf，也就没法自己算 BM25；
- 一张 `(chunk_id, term) → tf` 的表可以直接 SQL 聚合出 df 与候选集，
  打分公式留在应用层（可调参、可单测），数据库只负责存取。

写入口径和 `tokenizer.tokenize()` 完全一致——这是唯一一处"分词器只在两个地方
被调用"（建索引 / 查查询），两边不一致就是召回率为零。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import insert

from lab.db.models import ChunkTerm
from lab.rag.lexical.tokenizer import term_frequencies

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

#: 一次 executemany 塞多少行。1587 个切片约 40 万行，分批写能把峰值内存压住，
#: 单批 5000 行在本地实测约 20ms。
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

    调用前提：`chunks` 里的 chunk_id 已经拿到（也就是 `flush()` 之后）。
    调用方负责事务边界——和 `index_document()` 的约定一致，本函数不 commit。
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

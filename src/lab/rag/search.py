"""向量检索：按余弦距离取最近邻切片。

`<=>` 必须与索引的 `vector_cosine_ops` 一致，否则不走 HNSW、退化成顺序扫描。
`distance` 是余弦距离；`score = 1 - distance`，不做 clamp（负分说明方向相反）。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from lab.db.models import Chunk, Document
from lab.rag.embedding.base import EmbeddingIdentity


@dataclass(frozen=True, slots=True)
class SearchHit:
    """一条检索结果：切片内容 + 溯源字段 + 距离。"""

    chunk_id: int
    document_id: uuid.UUID
    filename: str
    doc_type: str
    page: int
    section: str | None
    kind: str
    content: str
    distance: float
    #: 精排分（qwen3-rerank 的 relevance_score）；没做精排时是 None。
    rerank_score: float | None = None
    #: 切片在文档里的序号，用于把同一处的相邻切片排在相邻位置。
    chunk_index: int = 0

    @property
    def score(self) -> float:
        """相似度（越大越像）= `1 - 距离`。"""
        return 1.0 - self.distance


def _distance_expr(vector: Sequence[float]) -> ColumnElement[float]:
    """构造 `embedding <=> :vector`；pgvector 的 `cosine_distance` 对 mypy 不可见，只能 `cast`。"""
    column = cast("Any", Chunk.embedding)
    return cast("ColumnElement[float]", column.cosine_distance(list(vector)))


async def search_chunks(
    session: AsyncSession,
    vector: Sequence[float],
    *,
    top_k: int = 5,
    space: EmbeddingIdentity | None = None,
) -> list[SearchHit]:
    """按余弦距离返回最近邻切片，附带文档级溯源字段。

    `embedding IS NULL` 的切片（解析了但没向量化）必须排除，否则白占 `LIMIT` 名额。
    """
    if top_k <= 0:
        raise ValueError(f"top_k 必须是正数，收到 {top_k}")

    distance = _distance_expr(vector).label("distance")
    statement = (
        select(
            Chunk.id,
            Chunk.doc_id,
            Document.filename,
            Document.doc_type,
            Chunk.page,
            Chunk.chunk_index,
            Chunk.section,
            Chunk.kind,
            Chunk.content,
            distance,
        )
        .join(Document, Document.id == Chunk.doc_id)
        .where(Chunk.embedding.is_not(None))
        .order_by(distance)
        .limit(top_k)
    )
    if space is not None:
        statement = statement.where(Document.meta.contains({"embedding": space}))
    rows = (await session.execute(statement)).all()
    return [
        SearchHit(
            chunk_id=int(row[0]),
            document_id=row[1],
            filename=str(row[2]),
            doc_type=str(row[3]),
            page=int(row[4]),
            chunk_index=int(row[5]),
            section=None if row[6] is None else str(row[6]),
            kind=str(row[7]),
            content=str(row[8]),
            distance=float(row[9]),
        )
        for row in rows
    ]

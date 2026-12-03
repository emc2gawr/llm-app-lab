"""按当前 embedder 重算库里已有切片的向量（换 embedding 模型/后端后不必重新上传）。

不重新解析文件：切片的文本、页码、序号都还在，只有向量需要换到新的空间。逐文档提交，
写完一份算一份，中途失败不影响已经完成的；`should_stop` 在每个文档之间检查。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lab.db.models import Chunk, Document
from lab.rag.embedding.base import Embedder
from lab.rag.errors import EmbeddingError

#: 单批条数。DashScope 的上限就是 10，本地服务也接受；批越小越容易在失败时重来。
DEFAULT_BATCH_SIZE = 10

#: `(已完成文档数, 文档总数, 已重算切片数)`。
Progress = Callable[[int, int, int], None]

#: 每个文档之间检查一次，返回 True 就停在文档边界（不会留下写了一半的文档）。
StopCheck = Callable[[], bool]


@dataclass(frozen=True, slots=True)
class ReindexReport:
    """一次重建的结果；`failed` 里是 `(文件名, 错误)`，单个文档失败不终止整次任务。"""

    documents: int
    chunks: int
    embedded: int
    failed: list[tuple[str, str]] = field(default_factory=list)
    cancelled: bool = False


def embedding_meta(embedder: Embedder) -> dict[str, Any]:
    """写回 `documents.meta.embedding`：与 `lab.rag.indexing._document_meta` 同形状。"""
    return {"provider": embedder.provider, "model": embedder.model, "dim": embedder.dim}


def _batches(count: int, size: int) -> Sequence[slice]:
    """把 `0..count` 切成下标区间；`size` 非法时抛错，别悄悄退化成逐条算。"""
    if size < 1:
        raise ValueError(f"batch_size 必须为正数，收到 {size}")
    return [slice(start, min(start + size, count)) for start in range(0, count, size)]


async def reembed_document(
    session: AsyncSession,
    document: Document,
    embedder: Embedder,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> int:
    """重算一份文档的全部切片，返回切片数。调用方负责提交/回滚。"""
    chunks = list(
        (
            await session.execute(
                select(Chunk).where(Chunk.doc_id == document.id).order_by(Chunk.chunk_index)
            )
        ).scalars()
    )
    for batch in _batches(len(chunks), batch_size):
        part = chunks[batch]
        vectors = await embedder.embed([chunk.content for chunk in part])
        if len(vectors) != len(part):
            raise EmbeddingError(
                "重算向量时上游返回的条数与切片数不一致",
                detail=f"文档 {document.filename}：期望 {len(part)}，收到 {len(vectors)}",
            )
        for chunk, vector in zip(part, vectors, strict=True):
            chunk.embedding = [float(value) for value in vector]
    document.meta = {**(document.meta or {}), "embedding": embedding_meta(embedder)}
    await session.flush()
    return len(chunks)


async def reembed_all(
    factory: async_sessionmaker[AsyncSession],
    embedder: Embedder,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    on_progress: Progress | None = None,
    should_stop: StopCheck | None = None,
) -> ReindexReport:
    """逐文档重算；每份文档一个会话，单文档出错记进 `failed` 后继续。"""
    async with factory() as session:
        rows = (
            await session.execute(
                select(Document.id, Document.filename).order_by(Document.filename, Document.id)
            )
        ).all()
    total = len(rows)
    chunks = 0
    embedded = 0
    failed: list[tuple[str, str]] = []

    for done, (doc_id, filename) in enumerate(rows, start=1):
        if should_stop is not None and should_stop():
            return ReindexReport(
                documents=total, chunks=chunks, embedded=embedded, failed=failed, cancelled=True
            )
        try:
            async with factory() as session:
                document = await session.get(Document, doc_id)
                count = 0
                if document is not None:
                    count = await reembed_document(
                        session, document, embedder, batch_size=batch_size
                    )
                    await session.commit()
        except Exception as exc:  # noqa: BLE001 - 单文档失败不该掐掉整次重建
            failed.append((filename, f"{type(exc).__name__}: {exc}"))
            count = 0
        chunks += count
        embedded += count
        if on_progress is not None:
            on_progress(done, total, embedded)

    return ReindexReport(documents=total, chunks=chunks, embedded=embedded, failed=failed)

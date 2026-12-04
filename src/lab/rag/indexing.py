"""把一份文件走完 解析 → 清洗 → 切片 → 向量化 → 入库，不含 HTTP 与 CLI。

幂等以整份文件为单位（`content_hash` 唯一，重复索引 `skipped=True`，重算要删 document
级联删切片）；事务边界留给调用方：这里只 `flush()`，失败时回滚会一起撤掉 document + chunks。
"""

from __future__ import annotations

import hashlib
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from lab.core.config import Settings, get_settings
from lab.db.models import Chunk, Document, ensure_embedding_dim
from lab.rag.chunking import ChunkDraft, chunk_document
from lab.rag.cleaning import clean_document
from lab.rag.embedding.base import Embedder, EmbeddingIdentity, embedding_meta
from lab.rag.embedding.cache import EmbeddingCache, MemoryEmbeddingCache, cache_key
from lab.rag.embedding.dashscope import make_embedder
from lab.rag.errors import EmptyTextLayerError, IndexParamsMismatchError
from lab.rag.lexical.index import store_terms
from lab.rag.parsing import parse_document


@dataclass(frozen=True, slots=True)
class EmbeddingPlan:
    """一次索引里要调用 API 算的、和能复用已有向量的各是哪些。"""

    to_embed: tuple[str, ...]
    reused: Mapping[str, tuple[float, ...]]

    @property
    def total(self) -> int:
        return len(self.to_embed) + len(self.reused)


@dataclass(frozen=True, slots=True)
class IndexStats:
    """一份文件的索引结果（给报告和测试断言用）。"""

    path: str
    document_id: uuid.UUID | None
    skipped: bool
    page_count: int
    chunk_count: int
    embedded_count: int
    reused_count: int
    api_calls: int
    elapsed_ms: float


def plan_embeddings(
    hashes: Sequence[str],
    *,
    known: Mapping[str, Sequence[float]],
) -> EmbeddingPlan:
    """纯函数：算出需要调用 API 的唯一内容哈希。

    先去重再看 `known` —— 同文重复切片只该算一次钱；顺序按首次出现。
    """
    unique = list(dict.fromkeys(hashes))
    reused: dict[str, tuple[float, ...]] = {}
    to_embed: list[str] = []
    for content_hash in unique:
        vector = known.get(content_hash)
        if vector is None:
            to_embed.append(content_hash)
        else:
            reused[content_hash] = tuple(float(value) for value in vector)
    return EmbeddingPlan(to_embed=tuple(to_embed), reused=reused)


def file_content_hash(path: Path) -> str:
    """整份文件的 sha256；分块读，不把大文件读进内存。"""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


async def _known_from_db(
    session: AsyncSession, hashes: Sequence[str], space: EmbeddingIdentity
) -> dict[str, tuple[float, ...]]:
    """跨次运行的向量缓存：库里已经有向量的同内容切片。"""
    if not hashes:
        return {}
    rows = await session.execute(
        select(Chunk.content_hash, Chunk.embedding)
        .join(Document, Document.id == Chunk.doc_id)
        .where(Document.meta.contains({"embedding": space}))
        .where(Chunk.content_hash.in_(list(hashes)))
        .where(Chunk.embedding.is_not(None))
    )
    known: dict[str, tuple[float, ...]] = {}
    for content_hash, embedding in rows.all():
        if embedding is None:  # 上面的 where 已经过滤，这里只是给类型收窄
            continue
        known.setdefault(content_hash, tuple(float(value) for value in embedding))
    return known


async def index_document(
    session: AsyncSession,
    path: str | Path,
    *,
    embedder: Embedder | None = None,
    cache: EmbeddingCache | None = None,
    settings: Settings | None = None,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
) -> IndexStats:
    """索引一份文件；调用方负责事务（`async with session.begin():`）。

    `chunk_size` / `chunk_overlap` 显式传入时覆盖配置并原样记进 `documents.meta`；同一文件
    已用别的参数索引过时抛 `IndexParamsMismatchError`，而不是静默 `skipped`。
    """
    started = time.perf_counter()
    settings = settings or get_settings()
    # 启动即校验：维度与表结构不一致时在调用 API 前失败，而不是等 INSERT 报错。
    ensure_embedding_dim(settings.embedding_dim)

    source = Path(path)
    size = settings.chunk_size if chunk_size is None else chunk_size
    gap = settings.chunk_overlap if chunk_overlap is None else chunk_overlap
    document_hash = file_content_hash(source)
    existing = await session.scalar(select(Document).where(Document.content_hash == document_hash))
    if existing is not None:
        recorded = (existing.meta or {}).get("chunk") or {}
        old_size = recorded.get("chunk_size")
        old_gap = recorded.get("chunk_overlap")
        if old_size is not None and (old_size, old_gap) != (size, gap):
            raise IndexParamsMismatchError(
                "这份文件已经用另一套切片参数索引过，不会覆盖",
                detail=(
                    f"文件：{source.name}；库里记录 chunk_size={old_size} / "
                    f"chunk_overlap={old_gap}，本次是 {size} / {gap}；"
                    "要重灌请先清库（scripts/index_corpus.py --reset-index）"
                ),
            )
        return IndexStats(
            path=str(source),
            document_id=existing.id,
            skipped=True,
            page_count=0,
            chunk_count=0,
            embedded_count=0,
            reused_count=0,
            api_calls=0,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )

    parsed = parse_document(source)
    cleaned = clean_document(parsed)
    drafts = chunk_document(cleaned.document, chunk_size=size, overlap=gap)
    if not drafts:
        raise EmptyTextLayerError(
            "清洗与切片之后没有内容，无法索引",
            detail=f"文件：{source.name}",
        )

    embedder = embedder or make_embedder(settings)
    space = embedding_meta(embedder)
    memory_cache: EmbeddingCache = cache if cache is not None else MemoryEmbeddingCache()
    hashes = [draft.content_hash for draft in drafts]
    unique = list(dict.fromkeys(hashes))

    keys = {content_hash: cache_key(space, content_hash) for content_hash in unique}
    known: dict[str, tuple[float, ...]] = {}
    for content_hash in unique:
        cached = memory_cache.get(keys[content_hash])
        if cached is not None:
            known[content_hash] = cached
    missing = [content_hash for content_hash in unique if content_hash not in known]
    known.update(await _known_from_db(session, missing, space))

    plan = plan_embeddings(hashes, known=known)
    text_by_hash = {draft.content_hash: draft.content for draft in drafts}

    if plan.to_embed:
        texts = [text_by_hash[content_hash] for content_hash in plan.to_embed]
        vectors = await embedder.embed(texts)
        for content_hash, computed in zip(plan.to_embed, vectors, strict=True):
            memory_cache.put(keys[content_hash], computed)
            known[content_hash] = tuple(float(value) for value in computed)

    document = Document(
        filename=source.name,
        doc_type=parsed.doc_type,
        content_hash=document_hash,
        page_count=parsed.page_count,
        status="indexed",
        meta=_document_meta(cleaned, drafts, space, chunk_size=size, chunk_overlap=gap),
    )
    session.add(document)
    # flush 拿到 document.id（PgUUID 的 server_default 在 INSERT 之后才生成）。
    await session.flush()

    chunk_rows = [
        Chunk(
            doc_id=document.id,
            chunk_index=draft.chunk_index,
            page=draft.page,
            kind=draft.kind,
            section=draft.section,
            content=draft.content,
            token_count=draft.token_count,
            content_hash=draft.content_hash,
            embedding=list(known[draft.content_hash]),
            meta=draft.to_meta(),
        )
        for draft in drafts
    ]
    session.add_all(chunk_rows)
    await session.flush()

    # 词频与向量同一事务：要么都写入，要么一起回滚，不会留下「有向量没词频」的半成品。
    await store_terms(session, [(chunk.id, chunk.content) for chunk in chunk_rows])

    return IndexStats(
        path=str(source),
        document_id=document.id,
        skipped=False,
        page_count=parsed.page_count,
        chunk_count=len(drafts),
        embedded_count=len(plan.to_embed),
        reused_count=len(plan.reused),
        api_calls=embedder.api_calls,
        elapsed_ms=(time.perf_counter() - started) * 1000.0,
    )


def _document_meta(
    cleaned: Any,
    drafts: Sequence[ChunkDraft],
    space: EmbeddingIdentity,
    *,
    chunk_size: int,
    chunk_overlap: int,
) -> dict[str, Any]:
    """把处理参数与统计记进 `documents.meta`（JSONB）。"""
    stats = cleaned.stats
    return {
        "page_mode": cleaned.document.meta.get("page_mode", "unknown"),
        "clean": stats.as_dict(),
        "chunk": {
            # 记实际用的值而不是 settings：documents.meta 是 W6 判定文档属于哪组实验的依据。
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
            "count": len(drafts),
            "oversized": sum(1 for draft in drafts if draft.oversized),
            "tables": sum(1 for draft in drafts if draft.kind == "table"),
            "notes": sum(1 for draft in drafts if draft.kind == "notes"),
        },
        # 必须取实际算向量的对象，否则 meta 会记下一个从未被调用过的模型名。
        "embedding": space,
    }

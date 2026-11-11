"""D5：把一份文件走完 解析 → 清洗 → 切片 → 向量化 → 入库。

这一层的职责只有"把已经验证过的四步串起来 + 管住向量复用"，不包含 HTTP 和 CLI。
三个设计选择：

1. **幂等以"整份文件"为单位**：`documents.content_hash` 唯一，同一份字节重复索引
   直接跳过（`skipped=True`），不会产生第二份向量。想重算就删掉那条 document（级联删切片）。
2. **向量复用分两层**：进程内缓存（同一轮里的重复文本）+ 库里已有向量（跨次运行）。
   第二层只认 `content_hash` 且 `embedding IS NOT NULL` 的切片 —— 解析失败留下的
   NULL 向量不会被误当成"算过了"。
3. **事务边界留给调用方**：这里只 `flush()`（拿到自增 id），不 `commit()`。
   一旦中途抛错，调用方的回滚会把 document + 全部 chunks 一起撤掉，
   **不会留下"文档有记录但切片缺失"的半成品**。

代价：失败的文档在库里查不到（`documents.status='failed'` 这条路径属于 D6 的上传接口，
那时是"先建记录再异步处理"，才有必要一边失败一边留痕）。这一取舍写进了决策文档 D15。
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
from lab.rag.embedding.base import Embedder
from lab.rag.embedding.cache import EmbeddingCache, MemoryEmbeddingCache
from lab.rag.embedding.dashscope import make_embedder
from lab.rag.errors import EmptyTextLayerError, IndexParamsMismatchError
from lab.rag.lexical.index import store_terms
from lab.rag.parsing import parse_document


@dataclass(frozen=True, slots=True)
class EmbeddingPlan:
    """一次索引里"要花钱算的"和"能白捡的"各是哪些。"""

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
    """纯函数：给定切片的内容哈希序列，算出需要调用 API 的唯一哈希。

    先去重**再**看 known：同一份文档里 200 个切片可能有 30 个重复文本，
    重复的只该算一次钱。顺序保持首次出现顺序，便于日志对照。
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
    """整份文件的 sha256（十六进制）。用 `hashlib.file_digest` 分块读，不把大文件读进内存。"""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


async def _known_from_db(
    session: AsyncSession, hashes: Sequence[str]
) -> dict[str, tuple[float, ...]]:
    """跨次运行的向量缓存：库里已经有向量的同内容切片。"""
    if not hashes:
        return {}
    rows = await session.execute(
        select(Chunk.content_hash, Chunk.embedding)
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
    """索引一份文件。调用方负责事务（`async with session.begin():`）。

    `chunk_size` / `chunk_overlap` 显式传入时覆盖配置，并且**原样**记进
    `documents.meta`。同一份文件已经用别的参数索引过时抛
    `IndexParamsMismatchError` 而不是静默 `skipped` —— 见该异常类的说明。
    """
    started = time.perf_counter()
    settings = settings or get_settings()
    # 启动即校验：配置的维度和表结构不一致时，早在调用 API 之前就失败，
    # 而不是等到 INSERT 报 "expected 1024 dimensions"。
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

    memory_cache: EmbeddingCache = cache or MemoryEmbeddingCache()
    hashes = [draft.content_hash for draft in drafts]
    unique = list(dict.fromkeys(hashes))

    known: dict[str, tuple[float, ...]] = {}
    for content_hash in unique:
        cached = memory_cache.get(content_hash)
        if cached is not None:
            known[content_hash] = cached
    for content_hash, vector in (await _known_from_db(session, unique)).items():
        known.setdefault(content_hash, vector)

    plan = plan_embeddings(hashes, known=known)
    embedder = embedder or make_embedder(settings)
    text_by_hash = {draft.content_hash: draft.content for draft in drafts}

    if plan.to_embed:
        texts = [text_by_hash[content_hash] for content_hash in plan.to_embed]
        vectors = await embedder.embed(texts)
        # 变量名别复用上面的 `vector`：那一个是 tuple（来自库/缓存），
        # 这一个是 list（来自 embedder），mypy 会判"同一个变量两种类型"。
        for content_hash, computed in zip(plan.to_embed, vectors, strict=True):
            memory_cache.put(content_hash, computed)
            known[content_hash] = tuple(float(value) for value in computed)

    document = Document(
        filename=source.name,
        doc_type=parsed.doc_type,
        content_hash=document_hash,
        page_count=parsed.page_count,
        status="indexed",
        meta=_document_meta(
            cleaned, drafts, settings, embedder=embedder, chunk_size=size, chunk_overlap=gap
        ),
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

    # 关键词索引（W5-M1）：切片主键要 flush 之后才拿得到，所以词频只能写在这里。
    # 与向量同一事务——要么都写进去，要么一起回滚，不会留下"有向量没词频"的半成品。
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
    settings: Settings,
    *,
    embedder: Embedder,
    chunk_size: int,
    chunk_overlap: int,
) -> dict[str, Any]:
    """把"这份文档是怎么被处理出来的"记进 `documents.meta`（JSONB）。

    不记这些，三个月后看到一条 `indexed` 记录，没人说得清它用的是哪套参数、
    清洗删了多少块。D6 的调试页会直接展示这个字段。
    """
    stats = cleaned.stats
    return {
        "page_mode": cleaned.document.meta.get("page_mode", "unknown"),
        "clean": stats.as_dict(),
        "chunk": {
            # 记的是"这一次实际用的值"，不是 settings 的值：显式传参时两者不同，
            # 而 documents.meta 是 W6 判断"这份文档属于哪一组实验"的唯一依据。
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
            "count": len(drafts),
            "oversized": sum(1 for draft in drafts if draft.oversized),
            "tables": sum(1 for draft in drafts if draft.kind == "table"),
            "notes": sum(1 for draft in drafts if draft.kind == "notes"),
        },
        # 这三行必须来自"实际算向量的那个对象"。写过 `settings.embedding_model`
        # 一次，结果整库的 meta 都记着一个从来没被调用过的模型名 —— 之后所有
        # "这批向量是哪个模型算的"排查都建立在脏数据上。
        "embedding": {
            "provider": embedder.provider,
            "model": embedder.model,
            "dim": embedder.dim,
        },
    }

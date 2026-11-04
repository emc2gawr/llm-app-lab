"""关键词检索端到端冒烟：入库 → 落词频 → BM25 查询 → 幂等。

不写死"哪个词应该命中"，而是**从库里取一个真实词条当查询**：
脚本只验证链路通不通，不依赖某份语料的具体内容，语料换了也不会假红。
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from sqlalchemy import delete, func, select

from lab.core.config import get_settings
from lab.db.models import Chunk, ChunkTerm, Document
from lab.db.session import dispose_engine, get_sessionmaker
from lab.rag.embedding.dashscope import make_embedder
from lab.rag.indexing import index_document
from lab.rag.lexical.bm25 import bm25_search
from lab.rag.lexical.tokenizer import tokenize
from lab.rag.parsing import SUPPORTED_SUFFIXES

CORPUS = Path("/mnt/e/learn/_corpus")
SAMPLE_COUNT = 3


def _fail(message: str) -> None:
    print(f"!! {message}")
    raise SystemExit(1)


def _pick_files(count: int = SAMPLE_COUNT) -> list[Path]:
    """挑几分"小而全"的语料：小的快，另加一份中文 PDF 验 bigram 切分。"""
    files = [
        path
        for path in CORPUS.rglob("*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
    ]
    files.sort(key=lambda path: path.stat().st_size)
    if not files:
        raise SystemExit(f"语料目录里没有可解析文件：{CORPUS}")

    picked = files[: count - 1]
    chinese = [
        path
        for path in files
        if path.suffix.lower() == ".pdf"
        and ("pbc" in path.name.lower() or "zh" in str(path.parent))
    ]
    if chinese:
        candidate = min(chinese, key=lambda path: path.stat().st_size)
        if candidate not in picked:
            picked.append(candidate)
    return picked


def _is_cjk_term(term: str) -> bool:
    return len(term) == 2 and all("\u4e00" <= char <= "\u9fff" for char in term)


async def _index_files() -> list[str]:
    settings = get_settings()
    embedder = make_embedder(settings, kind="hash")
    session_factory = get_sessionmaker()
    files = _pick_files()
    names: list[str] = []

    async with session_factory() as session:
        # 先清掉同名旧记录：本脚本要验"新索引会写词频"，不能命中 skipped 分支。
        for path in files:
            await session.execute(delete(Document).where(Document.filename == path.name))
        await session.commit()

        for path in files:
            async with session.begin():
                stats = await index_document(session, path, embedder=embedder, settings=settings)
            names.append(path.name)
            print(
                f"  索引 {path.name}: {stats.page_count} 页 / {stats.chunk_count} 切片"
                f" / 新算 {stats.embedded_count} / {stats.elapsed_ms:.0f}ms"
            )
    return names


async def _check() -> int:
    session_factory = get_sessionmaker()

    async with session_factory() as session:
        chunks = int(await session.scalar(select(func.count()).select_from(Chunk)) or 0)
        terms = int(await session.scalar(select(func.count()).select_from(ChunkTerm)) or 0)
        print(f"库内：chunks={chunks} chunk_terms={terms}")
        if terms == 0:
            _fail("chunk_terms 一行都没有——index_document() 没有写词频")

        # 取一个真实词条当查询词：链路通就一定命中，不依赖语料内容。
        # 优先挑纯中文 bigram，这样也顺带验证了"查询侧和索引侧分词口径一致"。
        frequent = await session.execute(
            select(ChunkTerm.term)
            .group_by(ChunkTerm.term)
            .order_by(func.count(ChunkTerm.chunk_id).desc())
            .limit(50)
        )
        candidates = [str(term) for (term,) in frequent.all()]
        if not candidates:
            _fail("取不到任何词条")
        probe = next((term for term in candidates if _is_cjk_term(term)), candidates[0])
        query_tokens = tokenize(str(probe))
        print(f"探针词条：{probe!r} → 查询词条 {query_tokens}")
        if not query_tokens:
            _fail(f"探针词条 {probe!r} 重新分词后为空——分词口径和落库时不一致")

        started = time.perf_counter()
        hits = await bm25_search(session, str(probe), top_k=5)
        elapsed_ms = (time.perf_counter() - started) * 1000

    if not hits:
        _fail(f"BM25 查 {probe!r} 一条都没命中")
    scores = [hit.score for hit in hits]
    if scores != sorted(scores, reverse=True):
        _fail(f"命中没有按分数降序：{scores}")
    if any(score <= 0 for score in scores):
        _fail(f"出现非正分数：{scores}")
    first = hits[0]
    if not first.filename or first.page < 1 or not first.content:
        _fail(f"首条命中缺溯源信息：{first}")

    print(f"查询 {probe!r} → {len(hits)} 条命中 / {elapsed_ms:.1f}ms")
    for hit in hits:
        snippet = hit.content.replace("\n", " ")[:40]
        print(f"  #{hit.rank} score={hit.score:.4f} {hit.filename} p{hit.page} | {snippet}")

    # 幂等：再入一次库，词频行数不能变（重复索引应被 documents.content_hash 挡掉）。
    async with session_factory() as session:
        before = int(await session.scalar(select(func.count()).select_from(ChunkTerm)) or 0)
    await _index_files()
    async with session_factory() as session:
        after = int(await session.scalar(select(func.count()).select_from(ChunkTerm)) or 0)
    if before != after:
        _fail(f"重复索引后词频行数变化：{before} → {after}")
    print(f"幂等：重复索引后 chunk_terms 仍是 {after} 行")

    print("LEXICAL SMOKE OK")
    return 0


async def main() -> int:
    try:
        await _index_files()
        return await _check()
    finally:
        await dispose_engine()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

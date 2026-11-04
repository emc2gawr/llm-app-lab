"""给"已经有向量、但还没词频"的切片补写 `chunk_terms`。

为什么需要它：W5-M1 之前入库的切片只有向量。迁移 `w5_0001` 只建表、不填数据；
如果直接上线混合检索，关键词那一路会**静默 0 命中**（查询有词、表里没行），
而不是报错——这类"静默降级"是检索系统里最难发现的问题，所以回填脚本要显式跑一次。

注意它**不需要重新调 embedding**：只读 `chunks.content` 重新分词，所以是纯 SQL +
CPU，21 份语料 1587 个切片约 2~3 秒、零 API 成本。
"""

from __future__ import annotations

import argparse
import asyncio
import time
from collections.abc import Sequence

from sqlalchemy import func, select

from lab.db.models import Chunk, ChunkTerm
from lab.db.session import dispose_engine, get_sessionmaker
from lab.rag.lexical.index import store_terms


async def _missing_chunks(limit: int | None) -> Sequence[tuple[int, str]]:
    """找出还没有词频的切片：`chunk_id not in (select distinct chunk_id from chunk_terms)`。"""
    session_factory = get_sessionmaker()
    statement = (
        select(Chunk.id, Chunk.content)
        .where(~select(ChunkTerm.chunk_id).where(ChunkTerm.chunk_id == Chunk.id).exists())
        .order_by(Chunk.id)
    )
    if limit is not None:
        statement = statement.limit(limit)

    async with session_factory() as session:
        rows = await session.execute(statement)
        return [(int(chunk_id), str(content)) for chunk_id, content in rows.all()]


async def main() -> int:
    parser = argparse.ArgumentParser(description="回填 chunk_terms")
    parser.add_argument("--limit", type=int, default=None, help="只处理前 N 个切片（调试用）")
    parser.add_argument("--batch-size", type=int, default=5000)
    parser.add_argument("--dry-run", action="store_true", help="只报告缺多少，不写库")
    args = parser.parse_args()

    started = time.perf_counter()
    missing = await _missing_chunks(args.limit)
    print(f"缺词频的切片：{len(missing)} 个")

    if args.dry_run or not missing:
        if not missing:
            print("无需回填")
        await dispose_engine()
        return 0

    session_factory = get_sessionmaker()
    inserted = 0
    async with session_factory() as session:
        async with session.begin():
            inserted = await store_terms(session, missing, batch_size=args.batch_size)

    async with session_factory() as session:
        total_chunks = int(await session.scalar(select(func.count()).select_from(Chunk)) or 0)
        total_terms = int(await session.scalar(select(func.count()).select_from(ChunkTerm)) or 0)

    elapsed_ms = (time.perf_counter() - started) * 1000
    print(f"写入 chunk_terms：{inserted} 行")
    print(f"库内：chunks={total_chunks} chunk_terms={total_terms}")
    print(f"耗时：{elapsed_ms:.0f}ms")

    await dispose_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

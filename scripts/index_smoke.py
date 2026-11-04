"""D5 真库验证：用离线 `HashEmbedder` 把 3 份真实文档写进 pgvector，再逐项断言。

为什么需要这个脚本（而不是只写单测）：单测能证明"我们发了什么请求"，但证明不了

- 向量真的写进了 `vector(1024)` 列；
- HNSW 索引真的被建出来、并且是 valid/ready 的；
- 余弦距离的语义是对的（自己查自己 ≈ 0，说明归一化和距离函数一致）；
- 重复索引同一份文件是**幂等**的（不会变成两份文档、两份向量）；
- 删文档会级联删切片。

这五件事只有真库能验。`HashEmbedder` 的向量没有语义，但**自洽性**足够验上面每一条。
真实 embedding 的语义质量另说（那是 W6 评测集的事）。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from sqlalchemy import delete, func, select, text

from lab.core.config import get_settings
from lab.db.models import Chunk, Document
from lab.db.session import dispose_engine, get_sessionmaker
from lab.rag.embedding.hash import HashEmbedder
from lab.rag.indexing import index_document
from lab.rag.parsing import SUPPORTED_SUFFIXES

_CORPUS = Path("/mnt/e/learn/_corpus")
_SAMPLE = 3


def _pick_files(directory: Path, count: int) -> list[Path]:
    files = sorted(
        path
        for path in directory.glob("**/*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
    )
    # 挑最小的几份：验证链路不需要大文件，跑得快、日志好读。
    files.sort(key=lambda path: path.stat().st_size)
    return files[:count]


def _fail(message: str) -> None:
    print(f"!! {message}")
    raise SystemExit(1)


async def _run() -> int:
    settings = get_settings()
    embedder = HashEmbedder(dim=settings.embedding_dim)
    files = _pick_files(_CORPUS, _SAMPLE)
    if len(files) < _SAMPLE:
        _fail(f"{_CORPUS} 里的样本不足 {_SAMPLE} 份")
    names = [path.name for path in files]
    print(f"样本：{', '.join(names)}")

    async with get_sessionmaker()() as session:
        # 0) 先清掉同名的旧记录（重跑幂等，也让"跳过"这条断言可复现）
        await session.execute(delete(Document).where(Document.filename.in_(names)))
        await session.commit()

        # 1) 索引
        stats_list = []
        for path in files:
            async with session.begin():
                stats = await index_document(session, path, embedder=embedder)
            stats_list.append(stats)
            print(
                f"  {path.name[:44]:46s} 页 {stats.page_count:3d} 切片 {stats.chunk_count:4d} "
                f"新算 {stats.embedded_count:4d} 复用 {stats.reused_count:3d} {stats.elapsed_ms:6.0f}ms"
            )

        doc_ids = [stats.document_id for stats in stats_list if stats.document_id]
        if len(doc_ids) != _SAMPLE:
            _fail(f"只索引成功 {len(doc_ids)} 份，期望 {_SAMPLE} 份")

        # 2) 文档状态与切片数
        docs = (
            await session.execute(
                select(Document.id, Document.status, Document.page_count).where(
                    Document.id.in_(doc_ids)
                )
            )
        ).all()
        if len(docs) != _SAMPLE:
            _fail(f"库里只有 {len(docs)} 条 document，期望 {_SAMPLE}")
        bad_status = [row for row in docs if row.status != "indexed"]
        if bad_status:
            _fail(f"有文档状态不是 indexed：{bad_status}")

        total_chunks = await session.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.doc_id.in_(doc_ids))
        )
        if not total_chunks:
            _fail("切片数为 0")
        print(f"  写入：{len(docs)} 份文档 / {total_chunks} 个切片 / 状态全部 indexed")

        # 3) 向量的列类型与维度（用数据库自己的判断，不信 Python 侧）
        bad_dim = await session.scalar(
            select(func.count())
            .select_from(Chunk)
            .where(Chunk.doc_id.in_(doc_ids))
            .where(func.vector_dims(Chunk.embedding) != settings.embedding_dim)
        )
        if bad_dim:
            _fail(f"有 {bad_dim} 个切片的向量维度不是 {settings.embedding_dim}")

        null_embeddings = await session.scalar(
            select(func.count())
            .select_from(Chunk)
            .where(Chunk.doc_id.in_(doc_ids))
            .where(Chunk.embedding.is_(None))
        )
        if null_embeddings:
            _fail(f"有 {null_embeddings} 个切片的 embedding 是 NULL")
        print(f"  维度：全部 {settings.embedding_dim} 维，无 NULL 向量")

        # 4) HNSW 索引存在、是 hnsw 类型、且 valid/ready
        hnsw = await session.scalar(
            text(
                "select count(*) from pg_indexes "
                "where indexname = 'ix_chunks_embedding_hnsw' and indexdef ilike '%USING hnsw%'"
            )
        )
        if not hnsw:
            _fail("找不到 HNSW 索引 ix_chunks_embedding_hnsw")
        ready = await session.scalar(
            text(
                "select count(*) from pg_index i "
                "join pg_class c on c.oid = i.indexrelid "
                "where c.relname = 'ix_chunks_embedding_hnsw' "
                "and i.indisvalid and i.indisready"
            )
        )
        if not ready:
            _fail("HNSW 索引存在但不可用（indisvalid/indisready 为假）")

        # 5) 余弦语义自洽：拿自己的向量查最近邻，必须是自己、距离 ≈ 0
        sample = (
            await session.execute(
                select(Chunk.id, Chunk.embedding)
                .where(Chunk.doc_id.in_(doc_ids))
                .order_by(Chunk.id)
                .limit(1)
            )
        ).one()
        sample_vector = sample.embedding
        nearest = (
            await session.execute(
                select(Chunk.id, Chunk.embedding.cosine_distance(sample_vector).label("distance"))
                .order_by(Chunk.embedding.cosine_distance(sample_vector))
                .limit(1)
            )
        ).one()
        if nearest.id != sample.id:
            _fail(f"最近邻不是自己：{nearest.id} != {sample.id}")
        if nearest.distance > 1e-6:
            _fail(f"自距离应该 ≈ 0，实际 {nearest.distance}")
        print(f"  余弦自检：最近邻是自己，distance={nearest.distance:.3e}")

        # 6) 幂等：同样文件再索引一次 → 全部跳过，库里的切片不变
        # 上面的 SELECT 会自动开启事务（autobegin），这里先 commit 收掉它，
        # 否则下面的 session.begin() 会报 "A transaction is already begun"。
        await session.commit()
        skipped = 0
        for path in files:
            async with session.begin():
                again = await index_document(session, path, embedder=embedder)
            skipped += 1 if again.skipped else 0
        if skipped != _SAMPLE:
            _fail(f"重复索引只跳过 {skipped}/{_SAMPLE} 份，幂等性不成立")
        chunks_after = await session.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.doc_id.in_(doc_ids))
        )
        if chunks_after != total_chunks:
            _fail(f"重复索引改变了切片数：{total_chunks} → {chunks_after}")
        print(f"  幂等：重复索引 {_SAMPLE} 份全部跳过，切片数仍为 {chunks_after}")

        # 7) 清理（让脚本可重复跑；也顺便验证级联删除）
        await session.execute(delete(Document).where(Document.id.in_(doc_ids)))
        await session.commit()
        remaining = await session.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.doc_id.in_(doc_ids))
        )
        if remaining:
            _fail(f"级联删除后仍残留 {remaining} 个切片")
        print(f"  清理：删除文档后残留切片 {remaining} 个（级联生效）")

    await dispose_engine()
    print("INDEX SMOKE OK")
    return 0


def main() -> int:
    return asyncio.run(_run())


if __name__ == "__main__":
    sys.exit(main())

"""W4-D1：真实数据库往返验证（Postgres 必须在跑，且已 `alembic upgrade head`）。

和 `tests/unit/test_db_models.py` 的分工：
    - 单测只编译 DDL，不碰数据库 → CI 的 ruff/mypy/pytest 那个 job 不需要 service container；
    - 这个脚本**真连库**，验证"迁移建出来的表 == 模型声明的表"，而且验证的是行为不是文本：
      插进去 → 读出来 → 余弦距离排序对了 → 删文档切片跟着没了。

用法：
    uv run python scripts/db_roundtrip.py
"""

from __future__ import annotations

import asyncio
import hashlib
import sys
import time
import uuid

from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from lab.core.config import get_settings
from lab.db.models import EMBEDDING_DIM, Chunk, Document, ensure_embedding_dim
from lab.db.session import dispose_engine, get_sessionmaker

EXPECTED_TABLES = {
    # alembic_version 是 alembic 自己建的，用来记"现在在哪个版本"
    "alembic_version",
    "chat_conversations",
    "chat_messages",
    "documents",
    "chunks",
    "chunk_terms",
    "conversations",
    "usage_events",
}


def _one_hot(position: int) -> list[float]:
    """构造一个 one-hot 向量：两个不同 position 的 one-hot 向量正交，余弦距离正好是 1。

    用这种向量而不是随机数，是为了让断言写得出确定的数字（0 和 1），
    而不是"看起来差不多"。
    """
    vector = [0.0] * EMBEDDING_DIM
    vector[position] = 1.0
    return vector


def _fail(message: str) -> None:
    print(f"!! {message}")
    raise SystemExit(1)


async def check_structure(session: AsyncSession) -> str:
    """表/列/索引是不是迁移该有的样子。返回 pgvector 版本号，用于打印。"""
    tables = set(
        (await session.execute(text("select tablename from pg_tables where schemaname = 'public'")))
        .scalars()
        .all()
    )
    missing = EXPECTED_TABLES - tables
    if missing:
        _fail(f"缺表 {sorted(missing)}——先跑 `uv run alembic upgrade head`")

    # 列的**实际类型**（不是模型里写了什么）：type modifier 必须带上维度。
    embedding_type = (
        await session.execute(
            text(
                "select format_type(a.atttypid, a.atttypmod) "
                "from pg_attribute a join pg_class c on c.oid = a.attrelid "
                "where c.relname = 'chunks' and a.attname = 'embedding'"
            )
        )
    ).scalar_one()
    if embedding_type != f"vector({EMBEDDING_DIM})":
        _fail(f"chunks.embedding 实际类型是 {embedding_type}，期望 vector({EMBEDDING_DIM})")

    indexdef = (
        await session.execute(
            text("select indexdef from pg_indexes where indexname = 'ix_chunks_embedding_hnsw'")
        )
    ).scalar_one_or_none()
    if indexdef is None:
        _fail("找不到 HNSW 索引 ix_chunks_embedding_hnsw")
    for token in ("USING hnsw", "vector_cosine_ops"):
        if token not in indexdef:
            _fail(f"HNSW 索引定义里缺 {token!r}：{indexdef}")

    # indisvalid/indisready：索引真的建成了（opclass 不匹配时 CREATE INDEX 会失败，
    # 但"建成了但无效"（比如并发建索引中断）只有这两列能看出来）。
    valid, ready = (
        await session.execute(
            text(
                "select i.indisvalid, i.indisready from pg_index i "
                "join pg_class c on c.oid = i.indexrelid "
                "where c.relname = 'ix_chunks_embedding_hnsw'"
            )
        )
    ).one()
    if not (valid and ready):
        _fail(f"HNSW 索引状态异常：indisvalid={valid} indisready={ready}")

    pgvector_version = (
        await session.execute(text("select extversion from pg_extension where extname = 'vector'"))
    ).scalar_one_or_none()
    return str(pgvector_version)


async def check_roundtrip(session: AsyncSession) -> dict[str, object]:
    """插入 → 读回 → 余弦排序 → 级联删除。返回用于打印的数字。"""
    content_hash = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    document = Document(
        filename="db_roundtrip_probe.pdf",
        doc_type="pdf",
        content_hash=content_hash,
        page_count=2,
    )
    session.add(document)
    await session.flush()  # flush 拿到 server_default 生成的 uuid

    chunks = [
        Chunk(
            doc_id=document.id,
            chunk_index=0,
            page=1,
            section="第 1 章 > 1.1 向量",
            content="切片 A：讲向量索引",
            kind="table",
            token_count=8,
            content_hash=hashlib.sha256(b"chunk-a").hexdigest(),
            embedding=_one_hot(0),
        ),
        Chunk(
            doc_id=document.id,
            chunk_index=1,
            page=2,
            section="第 2 章 > 2.1 检索",
            content="切片 B：讲完全不同的主题",
            kind="text",
            token_count=9,
            content_hash=hashlib.sha256(b"chunk-b").hexdigest(),
            embedding=_one_hot(1),
        ),
    ]
    session.add_all(chunks)
    await session.commit()

    # 读回：确认页页码等元数据是真的落库了，不是只活在 Python 对象里。
    read_back = (
        await session.execute(
            select(Chunk.page, Chunk.chunk_index, Chunk.kind)
            .where(Chunk.doc_id == document.id)
            .order_by(Chunk.chunk_index)
        )
    ).all()
    if read_back != [(1, 0, "table"), (2, 1, "text")]:
        _fail(f"读回的 (page, chunk_index, kind) 不对：{read_back}")

    # 余弦检索：查询向量 = 切片 A 的向量，最近的必须就是切片 A。
    query_vector = _one_hot(0)
    distance = Chunk.embedding.cosine_distance(query_vector)
    ranked = (
        await session.execute(
            select(Chunk.page, distance.label("distance"))
            .where(Chunk.doc_id == document.id)
            .order_by(distance)
            .limit(2)
        )
    ).all()
    nearest_page, nearest_distance = ranked[0]
    farthest_page, farthest_distance = ranked[1]
    if nearest_page != 1 or nearest_distance > 1e-9:
        _fail(f"最近邻不是切片 A：page={nearest_page} distance={nearest_distance}")
    if farthest_page != 2 or abs(farthest_distance - 1.0) > 1e-6:
        _fail(f"最远邻不对：page={farthest_page} distance={farthest_distance}")

    # kind 的取值由 CHECK 约束守住：写错值必须是 DB 拒绝，而不是等到 D6
    # 的调试页里出现一堆 kind='image' 的怪切片才发现。
    reject_document = Document(
        filename="db_roundtrip_reject.pdf",
        doc_type="pdf",
        content_hash=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
        page_count=1,
    )
    session.add(reject_document)
    await session.flush()
    # 用 SAVEPOINT 包住这次"故意失败"：直接 session.rollback() 会把前面写入的
    # document + 2 个切片一起回滚掉（第一次跑就是这么挂的：级联删除断言变成了
    # 在空表上跑，连接还被标成 invalid，下一次 checkout 直接 MissingGreenlet）。
    try:
        async with session.begin_nested():
            session.add(
                Chunk(
                    doc_id=reject_document.id,
                    chunk_index=0,
                    page=1,
                    kind="image",
                    content="kind 不在 CHECK 清单里",
                    token_count=1,
                    content_hash=hashlib.sha256(b"chunk-bad-kind").hexdigest(),
                )
            )
            await session.flush()
    except IntegrityError:
        pass
    else:
        _fail("kind='image' 没有被 CHECK 约束拒绝")

    # 级联删除：删文档，切片必须一起走（否则会留下找不到出处的"孤儿向量"）。
    # 顺手把那份「故意写坏」的文档一起删掉，别给下一次冒烟留一行垃圾数据。
    await session.execute(
        delete(Document).where(Document.id.in_([document.id, reject_document.id]))
    )
    await session.commit()
    remaining = (
        await session.execute(
            select(func.count()).select_from(Chunk).where(Chunk.doc_id == document.id)
        )
    ).scalar_one()
    if remaining != 0:
        _fail(f"删文档后还剩 {remaining} 个切片，级联删除没生效")

    return {
        "document_id": str(document.id),
        "nearest_page": nearest_page,
        "nearest_distance": nearest_distance,
        "farthest_distance": farthest_distance,
        "remaining_chunks": remaining,
        "kind_checked": "text/table 读回一致，非法 kind 被 CHECK 拒绝",
    }


async def main() -> int:
    settings = get_settings()
    # 启动期自检：配置维度和 DDL 维度必须一致，否则写入一定失败（而且会失败在 D5 跑到一半）。
    ensure_embedding_dim(settings.embedding_dim)

    started = time.perf_counter()
    sessionmaker = get_sessionmaker()
    try:
        async with sessionmaker() as session:
            pgvector_version = await check_structure(session)
            metrics = await check_roundtrip(session)
    finally:
        await dispose_engine()

    elapsed_ms = (time.perf_counter() - started) * 1000
    print("      表结构：5 张表（含 alembic_version）/ vector 列类型 / HNSW 索引 OK")
    print(f"      pgvector 扩展版本：{pgvector_version}")
    print(f"      写入：1 document + 2 chunks（{EMBEDDING_DIM} 维向量，kind=table/text）")
    print(f"      kind 约束：{metrics['kind_checked']}")
    print(
        f"      余弦检索：最近 page={metrics['nearest_page']} "
        f"distance={metrics['nearest_distance']:.3e}"
    )
    print(f"                  最远 distance={metrics['farthest_distance']:.3f}（正交向量应为 1）")
    print(f"      级联删除：残留切片 {metrics['remaining_chunks']} 个")
    print(f"      耗时：{elapsed_ms:.0f}ms")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

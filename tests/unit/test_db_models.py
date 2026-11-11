"""W4-D1：表结构（纯 DDL 编译，不连数据库、不需要 docker）。

这些断言的目的不是"测 SQLAlchemy 会不会编译"，而是把**决策钉在测试里**：
向量维度是 1024、page 是 NOT NULL、索引是 HNSW+余弦且带 m/ef_construction、
删文档会级联删切片。以后谁改掉其中一条，测试先红，
而不是等 D6 检索效果变差、或者 D2 悄悄丢页码时才发现。
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from lab.core.errors import ConfigError
from lab.db.base import Base
from lab.db.models import (
    CHUNK_KINDS,
    DOC_STATUSES,
    EMBEDDING_DIM,
    Chunk,
    Document,
    ensure_embedding_dim,
)
from lab.db.session import dispose_engine, get_engine, get_sessionmaker


def _ddl(table_name: str) -> str:
    table = Base.metadata.tables[table_name]
    return str(CreateTable(table).compile(dialect=postgresql.dialect()))


def _table(model: type[Base]) -> sa.Table:
    """把 `__table__` 收窄成 `Table`。

    声明式类的 `__table__` 在类型标注里是 `FromClause`（映射目标也可能是 select），
    运行时才是 `Table`；测试要读 `.constraints` / `.indexes`，所以在这里显式收窄一次。
    """
    table = model.__table__
    assert isinstance(table, sa.Table)
    return table


def _check_constraint(table: sa.Table, name_suffix: str) -> sa.CheckConstraint:
    for constraint in table.constraints:
        if isinstance(constraint, sa.CheckConstraint) and name_suffix in str(constraint.name or ""):
            return constraint
    raise AssertionError(f"{table.name} 上找不到名字含 {name_suffix!r} 的 CHECK 约束")


# ---------------------------------------------------------------------------
# 表集合
# ---------------------------------------------------------------------------


def test_seven_tables_are_registered() -> None:
    # 少一张就说明 models.py 漏了类，或者没被 alembic/env.py import 到。
    # 七张：W4/W5 的五张 + W6.5 补 3 的对话页两张。
    assert set(Base.metadata.tables) == {
        "chat_conversations",
        "chat_messages",
        "documents",
        "chunks",
        "chunk_terms",
        "conversations",
        "usage_events",
    }


def test_constraints_are_named_by_convention() -> None:
    # 命名约定生效的证据：主键叫 pk_documents，而不是 Postgres 默认的 documents_pkey。
    assert _table(Document).primary_key.name == "pk_documents"
    assert _table(Chunk).primary_key.name == "pk_chunks"


# ---------------------------------------------------------------------------
# 向量列：维度是 DDL 常量
# ---------------------------------------------------------------------------


def test_embedding_column_is_vector_1024() -> None:
    # 实测渲染结果是 `embedding VECTOR(1024)`（大写 VECTOR），这里忽略大小写比较。
    assert f"VECTOR({EMBEDDING_DIM})" in _ddl("chunks").upper()
    assert EMBEDDING_DIM == 1024


def test_embedding_column_is_nullable_for_two_phase_ingest() -> None:
    # 解析入库和向量化入库解耦：D5 中途断网，已解析的切片还留在库里可以续跑。
    assert Chunk.__table__.c.embedding.nullable is True


def test_ensure_embedding_dim_accepts_matching_value() -> None:
    ensure_embedding_dim(1024)  # 不抛就是通过


def test_ensure_embedding_dim_rejects_mismatch() -> None:
    with pytest.raises(ConfigError) as exc_info:
        ensure_embedding_dim(768)
    assert "768" in exc_info.value.message
    assert str(EMBEDDING_DIM) in exc_info.value.message


# ---------------------------------------------------------------------------
# 可溯源元数据：page / chunk_index / content 是 NOT NULL
# ---------------------------------------------------------------------------


def test_provenance_columns_are_not_null() -> None:
    # 课程要求"元数据完整到页码"。写成 NOT NULL，D2/D3 忘记传页码时插入会直接失败，
    # 不可能悄悄丢页码然后在 D6 引用不到原文。
    for column_name in (
        "page",
        "chunk_index",
        "kind",
        "content",
        "token_count",
        "content_hash",
    ):
        assert Chunk.__table__.c[column_name].nullable is False, column_name


def test_page_must_start_from_one() -> None:
    check = _check_constraint(_table(Chunk), "page_positive")
    assert "page >= 1" in str(check.sqltext)


def test_chunk_is_unique_within_document() -> None:
    uniques = {c.name for c in _table(Chunk).constraints if isinstance(c, sa.UniqueConstraint)}
    assert "uq_chunks_doc_id_chunk_index" in uniques


def test_document_content_hash_is_unique() -> None:
    # 同一份文件重复上传不产生第二份向量，避免 top-k 里出现两条一模一样的片段。
    uniques = {c.name for c in _table(Document).constraints if isinstance(c, sa.UniqueConstraint)}
    assert "uq_documents_content_hash" in uniques


def test_status_check_covers_every_state() -> None:
    check = _check_constraint(_table(Document), "status")
    sqltext = str(check.sqltext)
    for status in DOC_STATUSES:
        assert status in sqltext, status


# ---------------------------------------------------------------------------
# 级联删除
# ---------------------------------------------------------------------------


def test_chunks_cascade_on_document_delete() -> None:
    (foreign_key,) = Chunk.__table__.c.doc_id.foreign_keys
    # ondelete 是 DB 层保证；ORM 侧的 passive_deletes 让 SQLAlchemy 不要先 SELECT 一遍
    # （500 页 PDF 上千切片，"一条语句"和"一千条语句"的差别）。
    assert foreign_key.ondelete == "CASCADE"
    assert foreign_key.column.table.name == "documents"


# ---------------------------------------------------------------------------
# HNSW 索引
# ---------------------------------------------------------------------------


def test_hnsw_index_ddl() -> None:
    index = next(i for i in _table(Chunk).indexes if i.name == "ix_chunks_embedding_hnsw")
    ddl = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
    assert "USING hnsw" in ddl
    # 余弦距离：查询里对应 <=> 操作符
    assert "vector_cosine_ops" in ddl
    # pgvector 默认参数，写在 DDL 里而不是指望"数据库默认值"
    assert "m = 16" in ddl
    assert "ef_construction = 64" in ddl


def test_hnsw_index_is_the_only_index_on_chunks_besides_the_unique() -> None:
    # 索引不是越多越好：写放大和磁盘都要钱。(doc_id, chunk_index) 的唯一约束
    # 已经能服务"按文档取切片"，所以不再单独给 doc_id 建索引。
    assert {i.name for i in _table(Chunk).indexes} == {"ix_chunks_embedding_hnsw"}


# ---------------------------------------------------------------------------
# engine / session 工厂（构造对象，不建连接）
# ---------------------------------------------------------------------------


def test_engine_uses_async_psycopg3_driver() -> None:
    try:
        engine = get_engine()
        # create_async_engine 不连库，所以这个测试在 CI 里没有 Postgres 也能跑。
        assert engine.dialect.name == "postgresql"
        assert engine.dialect.driver == "psycopg"
        assert engine.dialect.is_async is True
    finally:
        get_engine.cache_clear()
        get_sessionmaker.cache_clear()


def test_sessionmaker_does_not_expire_objects_on_commit() -> None:
    try:
        factory = get_sessionmaker()
        # expire_on_commit=True 时，commit 后读对象属性会触发隐式 IO，
        # 在 async 上下文里直接抛 MissingGreenlet——而且通常在序列化响应体时才炸。
        assert factory.kw["expire_on_commit"] is False
        assert factory.kw["autoflush"] is False
    finally:
        get_engine.cache_clear()
        get_sessionmaker.cache_clear()


async def test_dispose_engine_is_safe_when_never_used() -> None:
    # 进程没碰过数据库时，dispose_engine 不能顺手造一个 engine 出来（那会白连一次库）。
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
    await dispose_engine()
    assert get_engine.cache_info().currsize == 0


# ---------------------------------------------------------------------------
# D3：块类型（表格必须整块给模型，PPT 备注是额外素材）
# ---------------------------------------------------------------------------


def test_chunk_kind_is_required_with_text_default() -> None:
    # 默认值写在 DB 侧：w4_0001 之后写进来的切片（如果有）被还原成正文，
    # D5 批量插入时也不必每条显式传 kind。
    column = Chunk.__table__.c.kind
    assert column.nullable is False
    assert column.server_default is not None
    assert "text" in str(column.server_default.arg)


def test_kind_check_covers_every_kind() -> None:
    check = _check_constraint(_table(Chunk), "kind")
    sqltext = str(check.sqltext)
    for kind in CHUNK_KINDS:
        assert kind in sqltext, kind
    # 三种就够：正文、表格、演讲者备注。加第四种要同时改 CHECK 和 D4 的分支，
    # 所以这条断言是"别顺手加值"的护栏。
    assert CHUNK_KINDS == ("text", "table", "notes")

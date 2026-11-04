"""w4_0001：RAG 数据侧初始表结构

Revision ID: w4_0001
Revises:
Create Date: 2026-11-03

手写而不是 `--autogenerate`：第一版 schema 值得每个字母自己看过一遍。
特别是 HNSW 的 `WITH (m, ef_construction)`，autogenerate 不会替你写；
等它生成完再手改，不如一开始就手写然后拿 autogenerate 做**反向核对**
（改完 models.py 跑 `alembic revision --autogenerate`，若生成了空迁移，
说明这份迁移和 models 完全一致——这是最好的 schema 一致性测试）。
"""

from __future__ import annotations

import pgvector.sqlalchemy
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "w4_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # vector 类型必须先装扩展。pgvector/pgvector:pg16 镜像里扩展是
    # "可安装但未启用"（pg_available_extensions 里能查到，但 pg_extension 里没有），
    # 所以这一步不是可选的：不装就报 `type "vector" does not exist`。
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "documents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("doc_type", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "meta",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
        # 同一份文件（内容相同）只允许一行：重复上传不产生第二份向量。
        sa.UniqueConstraint("content_hash", name="uq_documents_content_hash"),
        sa.CheckConstraint(
            "status in ('pending', 'parsing', 'parsed', 'indexed', 'failed')",
            name="ck_documents_status",
        ),
    )

    op.create_table(
        "chunks",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("doc_id", postgresql.UUID(as_uuid=True), nullable=False),
        # 文档内顺序：既是排序依据，也是 D6 "取相邻块扩展上下文"的依据。
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        # 页码从 1 开始，NOT NULL —— 本周最重要的一条约束（见 models.py docstring）。
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column("section", sa.Text(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        # 允许 NULL：解析入库 ≠ 向量化入库，两个阶段解耦，D5 断了可以续跑。
        sa.Column("embedding", pgvector.sqlalchemy.Vector(dim=1024), nullable=True),
        sa.Column(
            "meta",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        # ON DELETE CASCADE：删文档时切片跟着走，不留"孤儿向量"污染检索结果。
        sa.ForeignKeyConstraint(
            ["doc_id"],
            ["documents.id"],
            name="fk_chunks_doc_id_documents",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_chunks"),
        # 这个唯一约束同时是"按文档取切片"的索引，所以不再单独给 doc_id 建索引。
        sa.UniqueConstraint("doc_id", "chunk_index", name="uq_chunks_doc_id_chunk_index"),
        sa.CheckConstraint("page >= 1", name="ck_chunks_page_positive"),
        sa.CheckConstraint("chunk_index >= 0", name="ck_chunks_chunk_index_non_negative"),
        sa.CheckConstraint("token_count > 0", name="ck_chunks_token_count_positive"),
    )

    # 检索用索引：HNSW + 余弦距离（查询里的 <=> 操作符）。
    # 不用 ivfflat：ivfflat 要求先有数据、且 lists 估错就会退化成全表扫，
    # 我们的管道是边灌边查（见 docs/decisions-w4.md §D4）。
    op.create_index(
        "ix_chunks_embedding_hnsw",
        "chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
        postgresql_with={"m": 16, "ef_construction": 64},
    )

    # W5 才写，W4 先建好表，免得 W5 第一天先写迁移。
    op.create_table(
        "conversations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer", sa.Text(), nullable=True),
        # 依据快照存 JSONB 而不是外键：答案当时的依据要能原样复现，
        # 哪怕之后切片被重新切过。
        sa.Column(
            "citations",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_conversations"),
    )

    # W3 的记账落点：日志会被轮转，metrics 只有聚合值，
    # "W4 一共花了多少钱"需要一行一行的事件。
    op.create_table(
        "usage_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completion_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cached_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_tokens", sa.Integer(), server_default="0", nullable=False),
        # Numeric(14, 8)：钱不能用 float 累计；8 位小数够存一次 $0.0000312 的调用。
        sa.Column(
            "cost_usd", sa.Numeric(precision=14, scale=8), server_default="0", nullable=False
        ),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_usage_events"),
    )
    op.create_index("ix_usage_events_created_at", "usage_events", ["created_at"])
    op.create_index("ix_usage_events_model", "usage_events", ["model"])


def downgrade() -> None:
    # 顺序必须和 upgrade 相反：先删引用方（chunks），再删被引用方（documents）。
    op.drop_index("ix_usage_events_model", table_name="usage_events")
    op.drop_index("ix_usage_events_created_at", table_name="usage_events")
    op.drop_table("usage_events")
    op.drop_table("conversations")
    op.drop_index("ix_chunks_embedding_hnsw", table_name="chunks")
    op.drop_table("chunks")
    op.drop_table("documents")
    # 扩展也一起收掉，保证 `upgrade head` → `downgrade base` 之后数据库真的回到初始态。
    op.execute("DROP EXTENSION IF EXISTS vector")

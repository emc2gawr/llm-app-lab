"""w5_0001：关键词索引表 chunk_terms

为什么单独建表，而不是给 chunks 加一列 `tsvector`：

1. `tsvector` 存的是规范化后的**词位**，读不出原始 `tf`。BM25 的分子是
   `tf * (k1 + 1) / (tf + k1 * 长度归一)`，没有 tf 就没法算。
2. `(chunk_id, term) → tf` 的行式表可以直接 `group by term` 聚出 df（文档频率），
   也可以 `where term in (...)` 取候选集；打分公式留在应用层，可调参、可单测。
3. 分词口径以后要换（bigram → jieba / zhparser）时，只需重建这张表，
   `chunks` 与向量一律不动。

代价（已写进 docs/decisions-w5.md）：行数变多。21 份语料 1587 个切片、约
40 万行；`tf` 是整数 + `term` 是短字符串，本地实测写入约 2.5s、磁盘 20MB 级。
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "w5_0001"
down_revision = "w4_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chunk_terms",
        sa.Column("chunk_id", sa.BigInteger(), nullable=False),
        sa.Column("term", sa.String(length=40), nullable=False),
        sa.Column("tf", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["chunk_id"],
            ["chunks.id"],
            name="fk_chunk_terms_chunk_id_chunks",
            ondelete="CASCADE",
        ),
        # 主键就是"一个切片里的一个词只出现一行"，天然去重；
        # (chunk_id, term) 的顺序让"按文档删词频"和级联删除都能走它。
        sa.PrimaryKeyConstraint("chunk_id", "term", name="pk_chunk_terms"),
        sa.CheckConstraint("tf > 0", name="ck_chunk_terms_tf_positive"),
    )
    # 查询永远长这样：`where term in (...) group by term`，所以需要 (term) 上的索引。
    op.create_index("ix_chunk_terms_term", "chunk_terms", ["term"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_chunk_terms_term", table_name="chunk_terms")
    op.drop_table("chunk_terms")

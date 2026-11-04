"""W4-D3：chunks 加 kind（正文 / 表格 / 演讲者备注）。

Revision ID: w4_0002
Revises: w4_0001

为什么这条列 D1 没建、要单独一个迁移：

    D1 的时候还不知道"表格要独立成块"这件事的形态。等到 D3 把表格转成 Markdown 才确定：
    检索时表格必须整块给出（表头和数据行不能被切散），而正文可以按段落切。
    所以 `kind` 不是装饰字段，它是 D4 切片器的一个**分支条件**。

    D1 的库是空库，本来可以在 w4_0001 里补一列就完；
    但 w4_0001 已经提交并推送过（b283a0e），改历史迁移会让已经跑过迁移的环境版本对不上。
    正确的做法是**加新迁移**，代价只有一次 `alembic upgrade`。
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "w4_0002"
down_revision = "w4_0001"
branch_labels = None
depends_on = None

CHUNK_KINDS = ("text", "table", "notes")


def upgrade() -> None:
    # server_default 是"给已有行的值"：w4_0001 之后、这条迁移之前写进来的切片都是正文，
    # 所以默认 text 是对历史数据的正确还原，不是随便挑的默认值。
    op.add_column(
        "chunks",
        sa.Column("kind", sa.String(length=16), nullable=False, server_default="text"),
    )
    op.create_check_constraint(
        "ck_chunks_kind",
        "chunks",
        "kind in " + str(CHUNK_KINDS).replace("[", "(").replace("]", ")"),
    )


def downgrade() -> None:
    op.drop_constraint("ck_chunks_kind", "chunks", type_="check")
    op.drop_column("chunks", "kind")

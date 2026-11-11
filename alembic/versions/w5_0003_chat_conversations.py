"""W6.5 补 3：对话页的两张表。

为什么新开两张表而不是给 `conversations` 加列，见 `src/lab/db/models.py` 里
`ChatConversation` 的 docstring —— 一句话版本：那张表的 `intent` 里 `chat` 已经
表示「寒暄」，再塞对话消息进去语义打架，而且它一轮两列装不下 system 消息和
per-message 的 meta。

`chat_messages.content` 允许空串但 NOT NULL：中断时留下的那条空助手消息
是**存在但没正文**，和「不存在」是两件事 —— 后者会让前端把中断位置记错。

Revision ID: w5_0003
Revises: w5_0002
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID

from alembic import op

revision = "w5_0003"
down_revision = "w5_0002"
branch_labels = None
depends_on = None

ROLES = ("user", "assistant")


def upgrade() -> None:
    """建 chat_conversations + chat_messages。"""
    op.create_table(
        "chat_conversations",
        sa.Column(
            "id",
            PgUUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("title", sa.Text(), nullable=False, server_default=""),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_chat_conversations_updated_at",
        "chat_conversations",
        ["updated_at"],
    )

    op.create_table(
        "chat_messages",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "conversation_id",
            PgUUID(as_uuid=True),
            sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False, server_default=""),
        sa.Column("meta", JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_chat_messages_conversation_id_id",
        "chat_messages",
        ["conversation_id", "id"],
    )
    op.create_check_constraint(
        "ck_chat_messages_role",
        "chat_messages",
        "role in " + str(ROLES).replace("[", "(").replace("]", ")"),
    )


def downgrade() -> None:
    """删表（先删子表，外键依赖决定了顺序不能反）。"""
    op.drop_constraint("ck_chat_messages_role", "chat_messages", type_="check")
    op.drop_index("ix_chat_messages_conversation_id_id", table_name="chat_messages")
    op.drop_table("chat_messages")
    op.drop_index("ix_chat_conversations_updated_at", table_name="chat_conversations")
    op.drop_table("chat_conversations")

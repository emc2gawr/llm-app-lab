"""W5-D5：让 `conversations` 真正承载多轮会话。

W4 建表时只留了 `question / answer / citations`，够存"一问一答的日志"，
但撑不起多轮：没有会话维度、没有轮次序号、没有"这一轮是拒答还是作答"的标记，
也没有记录"模型实际拿哪个问题去检索的"（改写过的问题）。

五个新列各管一件事：

- `session_id`：把同一通对话的轮次串起来。默认 `''` 是为了兼容历史行（W4 没写过数据，
  但给空默认值让迁移在"已有数据"的生产库里也能安全追加 NOT NULL 列）。
- `turn_index`：轮次序号，配合 `created_at` 做稳定排序（同一毫秒写入时靠它定序）。
- `rewritten_question`：改写后的问题。出现的 badcase 一半要靠它复盘
  ——"是检索错了，还是改写先把问题带歪了"。
- `intent`：`knowledge / chat / tool`。规则分流的结果落库，才能统计"多少提问根本不该检索"。
- `abstained`：这一轮是拒答还是作答。拒答率是 W6 的核心指标之一，不落库就没法算。

Revision ID: w5_0002
Revises: w5_0001
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "w5_0002"
down_revision = "w5_0001"
branch_labels = None
depends_on = None

INTENTS = ("knowledge", "chat", "tool")


def upgrade() -> None:
    """给 conversations 加会话维度。"""
    op.add_column(
        "conversations",
        sa.Column("session_id", sa.String(length=64), nullable=False, server_default=""),
    )
    op.add_column(
        "conversations",
        sa.Column("turn_index", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("conversations", sa.Column("rewritten_question", sa.Text(), nullable=True))
    op.add_column(
        "conversations",
        sa.Column("intent", sa.String(length=16), nullable=False, server_default="knowledge"),
    )
    op.add_column(
        "conversations",
        sa.Column("abstained", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_check_constraint(
        "ck_conversations_turn_index_non_negative", "conversations", "turn_index >= 0"
    )
    op.create_check_constraint(
        "ck_conversations_intent",
        "conversations",
        "intent in " + str(INTENTS).replace("[", "(").replace("]", ")"),
    )
    op.create_index(
        "ix_conversations_session_created",
        "conversations",
        ["session_id", "created_at"],
    )


def downgrade() -> None:
    """回退到 W4 的一问一答日志形态。"""
    op.drop_index("ix_conversations_session_created", table_name="conversations")
    op.drop_constraint("ck_conversations_intent", "conversations", type_="check")
    op.drop_constraint("ck_conversations_turn_index_non_negative", "conversations", type_="check")
    op.drop_column("conversations", "abstained")
    op.drop_column("conversations", "intent")
    op.drop_column("conversations", "rewritten_question")
    op.drop_column("conversations", "turn_index")
    op.drop_column("conversations", "session_id")

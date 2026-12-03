"""对话页落库：保存是「全量覆盖」（DELETE + INSERT，天然幂等），列表不读消息正文。

删会话靠外键 CASCADE；`updated_at` 在同一次事务里显式 set（ORM `onupdate` 对 execute(update()) 不生效）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from lab.db.models import ChatConversation, ChatMessage

#: 侧栏列表一次最多返回多少条会话。
DEFAULT_LIST_LIMIT = 100
MAX_LIST_LIMIT = 500

#: 列表里 `preview` 的截断长度。80 个字符够侧栏一行显示，也够认出是哪一通对话。
PREVIEW_CHARS = 80


def _preview_of(content: str) -> str:
    """压掉换行再截断：消息里的换行会把侧栏那一行撑成多行。"""
    flat = " ".join(content.split())
    return flat[:PREVIEW_CHARS]


async def list_conversations(
    session: AsyncSession,
    *,
    limit: int = DEFAULT_LIST_LIMIT,
) -> list[dict[str, Any]]:
    """按最近更新倒序取会话摘要：只查会话表 + count/最后一条的相关子查询，不读整段消息。"""
    bounded = max(1, min(limit, MAX_LIST_LIMIT))
    rows = (
        await session.execute(
            select(*_summary_query())
            .order_by(ChatConversation.updated_at.desc(), ChatConversation.id.desc())
            .limit(bounded)
        )
    ).all()
    return [_summary_row(row) for row in rows]


def _summary_query() -> tuple[Any, ...]:
    """列表与「单个会话摘要」共用的列集合（两处必须同形，否则 PATCH 后计数会看起来丢了消息）。"""
    last_content = (
        select(ChatMessage.content)
        .where(ChatMessage.conversation_id == ChatConversation.id)
        .order_by(ChatMessage.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    message_count = (
        select(func.count())
        .select_from(ChatMessage)
        .where(ChatMessage.conversation_id == ChatConversation.id)
        .scalar_subquery()
    )
    return (
        ChatConversation.id,
        ChatConversation.title,
        ChatConversation.model,
        ChatConversation.created_at,
        ChatConversation.updated_at,
        message_count.label("message_count"),
        last_content.label("last_content"),
    )


def _summary_row(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "model": row.model,
        "message_count": row.message_count or 0,
        "preview": _preview_of(row.last_content or ""),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def summary_of(session: AsyncSession, conversation_id: uuid.UUID) -> dict[str, Any] | None:
    """单个会话的摘要（与列表里的一行同形）。找不到返回 None。"""
    row = (
        await session.execute(
            select(*_summary_query()).where(ChatConversation.id == conversation_id)
        )
    ).one_or_none()
    return None if row is None else _summary_row(row)


async def get_conversation(
    session: AsyncSession, conversation_id: uuid.UUID
) -> tuple[ChatConversation, list[ChatMessage]] | None:
    """读一个会话的元信息 + 全部消息（按写入顺序）。找不到返回 None。"""
    conversation = await session.get(ChatConversation, conversation_id)
    if conversation is None:
        return None
    messages = list(
        (
            await session.execute(
                select(ChatMessage)
                .where(ChatMessage.conversation_id == conversation_id)
                .order_by(ChatMessage.id)
            )
        )
        .scalars()
        .all()
    )
    return conversation, messages


def _same_messages(existing: list[Any], incoming: list[dict[str, Any]]) -> bool:
    """内容是否一字不差；只比 role/content/meta，不比 id 与时间。"""
    if len(existing) != len(incoming):
        return False
    for row, item in zip(existing, incoming, strict=True):
        if row.role != item["role"] or row.content != item["content"]:
            return False
        if (row.meta or None) != (item.get("meta") or None):
            return False
    return True


async def save_conversation(
    session: AsyncSession,
    conversation_id: uuid.UUID,
    *,
    title: str,
    model: str | None,
    messages: list[dict[str, Any]],
) -> ChatConversation:
    """全量覆盖保存：新建或替换整段消息。**只 flush，不 commit**（事务边界留给路由）。"""
    # 同一会话的并发保存必须串行化：两条 PUT 都做「删光 + 插入自己这一份」，
    # 后一条的 DELETE 看不见前一条未提交的行，两份消息都会留下（线上表现「4 条变 8 条」）。
    # SELECT ... FOR UPDATE 对首次保存无效（还没有行可锁）；advisory lock 按 id 加在
    # 事务上，事务结束自动释放，而项目本来就只跑 Postgres。
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": str(conversation_id)},
    )

    conversation = await session.get(ChatConversation, conversation_id)
    now = datetime.now(UTC)
    if conversation is None:
        conversation = ChatConversation(
            id=conversation_id,
            title=title,
            model=model,
            created_at=now,
            updated_at=now,
        )
        session.add(conversation)
    else:
        # 打开旧会话时前端会顺手存一次；内容没变就不动 `updated_at`，
        # 否则侧栏那一通对话会被顶到「今天」，看起来像刚聊过。
        unchanged = conversation.title == title and conversation.model == model
        if unchanged:
            existing = list(
                (
                    await session.execute(
                        select(ChatMessage)
                        .where(ChatMessage.conversation_id == conversation_id)
                        .order_by(ChatMessage.id)
                    )
                )
                .scalars()
                .all()
            )
            if _same_messages(existing, messages):
                return conversation
        conversation.title = title
        conversation.model = model
        conversation.updated_at = now
        # 先删后插：用 `delete()` 而不是逐条 `session.delete(row)`，后者 N 条消息 N 次往返。
        await session.execute(
            delete(ChatMessage).where(ChatMessage.conversation_id == conversation_id)
        )

    await session.flush()

    for item in messages:
        session.add(
            ChatMessage(
                conversation_id=conversation_id,
                role=item["role"],
                content=item["content"],
                meta=item.get("meta"),
                created_at=now,
            )
        )
    await session.flush()
    return conversation


async def rename_conversation(
    session: AsyncSession, conversation_id: uuid.UUID, *, title: str
) -> ChatConversation | None:
    """只改标题。找不到返回 None（路由据此回 404）。"""
    conversation = await session.get(ChatConversation, conversation_id)
    if conversation is None:
        return None
    conversation.title = title
    conversation.updated_at = datetime.now(UTC)
    await session.flush()
    return conversation


async def delete_conversation(session: AsyncSession, conversation_id: uuid.UUID) -> bool:
    """删会话；消息靠外键 CASCADE 一起没。返回是否真的删掉了。"""
    conversation = await session.get(ChatConversation, conversation_id)
    if conversation is None:
        return False
    await session.delete(conversation)
    await session.flush()
    return True

"""W6.5 补 3：对话页落库的读写实现。

三条约束决定了这个模块的形状：

1. **保存是「全量覆盖」**：一次对话几十条消息，`DELETE + INSERT` 比维护「客户端
   存到第几条」的增量游标便宜得多，而且天然幂等 —— 网络的自动重试不会变出重复消息。
   `updated_at` 在同一次事务里显式 set，不依赖 ORM 的 `onupdate` 钩子（那个钩子在
   `session.execute(update(...))` 这条路上不生效，属于「不报错但也不工作」的坏）。

2. **列表不读消息正文**：侧栏要的是「标题 + 时间 + 几条 + 最后一句预览」。
   预览用一条相关子查询取最后一条，而不是把整个会话的消息捞出来在 Python 里截 ——
   后者在对话变长之后会变成每打开一次侧栏就读几百 KB。

3. **删会话靠外键 CASCADE**：`chat_messages.conversation_id` 是
   `ondelete="CASCADE"`，所以 `DELETE FROM chat_conversations` 一条语句就完了。
   在应用层先删消息再删会话的写法，会在删除失败时留下孤儿消息。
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
    """按最近更新倒序取会话摘要。

    只查 `chat_conversations` + 三条聚合/相关子查询，不读整段消息：
    `message_count` 走 `count()`，`preview` 走「最后一条消息」的相关子查询。
    """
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
    """列表与「单个会话摘要」共用的列集合。

    抽出来是为了让两处永远返回同一个形状 —— 否则 PATCH 之后返回的
    `message_count` 和列表里看到的可能不一致，前端会以为保存丢了消息。
    """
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


async def save_conversation(
    session: AsyncSession,
    conversation_id: uuid.UUID,
    *,
    title: str,
    model: str | None,
    messages: list[dict[str, Any]],
) -> ChatConversation:
    """全量覆盖保存：新建或替换整段消息。**只 flush，不 commit。**

    事务边界留给路由，因为「这次保存要不要和别的写一起提交」是路由的决定。
    """
    # 同一个会话的并发保存必须串行化，否则会把消息写重。
    #
    # 两条同时到达的 PUT 都会做「删掉所有消息 + 插入自己这一份」。后一条的
    # DELETE 看不见前一条刚插入的行 —— 那些行在它的事务快照里还不存在 ——
    # 于是两份消息都留下。线上表现是「4 条变 8 条」，每条都出现两遍。
    #
    # `SELECT ... FOR UPDATE` 解决不了：会话第一次保存时还没有行可锁。
    # 咨询锁（advisory lock）按 id 加在事务上，两种情形都能用，事务结束自动
    # 释放，不需要额外的解锁路径。项目本来就只跑 Postgres（`PgUUID`、`JSONB`、
    # `gen_random_uuid()` 都是它的方言），为这一个并发正确性问题用它的锁是
    # 诚实的，不是把一个可换库的抽象弄脏。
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
        conversation.title = title
        conversation.model = model
        conversation.updated_at = now
        # 先删后插：全量覆盖。用 `delete()` 而不是逐条 `session.delete(row)`，
        # 后者会先把所有行 SELECT 出来再逐条 DELETE（N 条消息 N 次往返）。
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

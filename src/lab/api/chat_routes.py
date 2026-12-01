"""对话页多会话的读写接口，全部挂在 `/v1/chat/conversations`。

保存是独立于生成的第二次请求，失败不影响对话本身；`PUT` 的 id 由客户端生成，重复 PUT 同一 id 即覆盖（幂等）。
"""

from __future__ import annotations

import uuid
from typing import Annotated, cast

from fastapi import Depends, FastAPI, Path, Query

from lab.api.auth import require_token
from lab.api.chat_schemas import (
    ConversationDeleted,
    ConversationDetail,
    ConversationList,
    ConversationMessage,
    ConversationPatch,
    ConversationSave,
    ConversationSummary,
    MessageRole,
)
from lab.api.rag_deps import SessionDep
from lab.chat import store
from lab.core.errors import AppError


class ConversationNotFoundError(AppError):
    """按 id 找不到会话。404 而不是 500：这是「那个东西不存在」，不是服务坏了。"""

    code = "conversation_not_found"


#: 路径参数声明。用类级别名是因为 `Path()` 写在默认值里会被 ruff B008 判为定义时求值。
ConversationIdPath = Annotated[uuid.UUID, Path(description="会话 id（客户端生成的 uuid）")]


def register_chat_routes(app: FastAPI) -> None:
    """把对话页的读写接口挂到应用上。"""

    @app.get(
        "/v1/chat/conversations",
        response_model=ConversationList,
        tags=["chat"],
        summary="对话列表（最近更新在前）",
        dependencies=[Depends(require_token)],
    )
    async def list_conversations(
        session: SessionDep,
        limit: int = Query(default=store.DEFAULT_LIST_LIMIT, ge=1, le=store.MAX_LIST_LIMIT),
    ) -> ConversationList:
        """侧栏用。只回标题/时间/条数/预览，不回正文。"""
        rows = await store.list_conversations(session, limit=limit)
        return ConversationList(
            conversations=[ConversationSummary.model_validate(row) for row in rows],
        )

    @app.get(
        "/v1/chat/conversations/{conversation_id}",
        response_model=ConversationDetail,
        tags=["chat"],
        summary="读一通对话的全部消息",
        dependencies=[Depends(require_token)],
    )
    async def get_conversation(
        session: SessionDep,
        conversation_id: ConversationIdPath,
    ) -> ConversationDetail:
        found = await store.get_conversation(session, conversation_id)
        if found is None:
            raise ConversationNotFoundError(f"会话不存在: {conversation_id}")
        conversation, messages = found
        return ConversationDetail(
            id=conversation.id,
            title=conversation.title,
            model=conversation.model,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
            messages=[
                ConversationMessage(
                    id=message.id,
                    # 库里有 ck_chat_messages_role，但 ORM 列类型是 str；不放宽 schema。
                    role=cast("MessageRole", message.role),
                    content=message.content,
                    meta=message.meta,
                )
                for message in messages
            ],
        )

    @app.put(
        "/v1/chat/conversations/{conversation_id}",
        response_model=ConversationSummary,
        tags=["chat"],
        summary="全量覆盖保存一通对话",
        dependencies=[Depends(require_token)],
    )
    async def save_conversation(
        payload: ConversationSave,
        session: SessionDep,
        conversation_id: ConversationIdPath,
    ) -> ConversationSummary:
        """整段消息全量覆盖。同一个 id 重复调用就是覆盖，幂等。"""
        # 空正文但带 meta 的消息要留（中止时的那半句）；纯空白且无 meta 的没有信息量。
        messages = [
            {"role": item.role, "content": item.content, "meta": item.meta}
            for item in payload.messages
            if item.content.strip() or item.meta
        ]
        conversation = await store.save_conversation(
            session,
            conversation_id,
            title=payload.title.strip(),
            model=payload.model,
            messages=messages,
        )
        # 保存是写操作，事务边界在这里自己收 —— `get_rag_session` 只 yield 不 commit。
        await session.commit()
        preview = ""
        for item in reversed(messages):
            if item["content"].strip():
                preview = store._preview_of(item["content"])
                break
        return ConversationSummary(
            id=conversation.id,
            title=conversation.title,
            model=conversation.model,
            message_count=len(messages),
            preview=preview,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
        )

    @app.patch(
        "/v1/chat/conversations/{conversation_id}",
        response_model=ConversationSummary,
        tags=["chat"],
        summary="只改会话标题",
        dependencies=[Depends(require_token)],
    )
    async def rename_conversation(
        payload: ConversationPatch,
        session: SessionDep,
        conversation_id: ConversationIdPath,
    ) -> ConversationSummary:
        """只改标题，不重写消息。"""
        conversation = await store.rename_conversation(
            session, conversation_id, title=payload.title.strip()
        )
        if conversation is None:
            raise ConversationNotFoundError(f"会话不存在: {conversation_id}")
        await session.commit()
        # 条数/预览现取一次：本次请求之前可能有别的客户端刚存过消息。
        summary = await store.summary_of(session, conversation_id)
        if summary is None:  # pragma: no cover - 刚 flush 过，不可能在这里消失
            raise ConversationNotFoundError(f"会话不存在: {conversation_id}")
        return ConversationSummary.model_validate(summary)

    @app.delete(
        "/v1/chat/conversations/{conversation_id}",
        response_model=ConversationDeleted,
        tags=["chat"],
        summary="删会话（消息一起没）",
        dependencies=[Depends(require_token)],
    )
    async def delete_conversation(
        session: SessionDep,
        conversation_id: ConversationIdPath,
    ) -> ConversationDeleted:
        deleted = await store.delete_conversation(session, conversation_id)
        if not deleted:
            raise ConversationNotFoundError(f"会话不存在: {conversation_id}")
        await session.commit()
        return ConversationDeleted(deleted=conversation_id)

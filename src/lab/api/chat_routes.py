"""W6.5 补 3：对话页多会话的读写接口。

四个动作，全部挂在 `/v1/chat/conversations`：

- `GET    /v1/chat/conversations`          列表（标题 + 时间 + 条数 + 预览）
- `GET    /v1/chat/conversations/{id}`     读全文
- `PUT    /v1/chat/conversations/{id}`     **全量覆盖**保存（id 由客户端给）
- `PATCH  /v1/chat/conversations/{id}`     只改标题
- `DELETE /v1/chat/conversations/{id}`     删会话（消息 CASCADE）

两条与「MVP 直觉」不同的设计：

**1. `PUT` 的 id 由客户端给，不是服务端生成。**
对话页的实际顺序是「我先在本地开一个会话、发了几句话，然后才想起来该保存」。
如果 id 必须由服务端分配，前端就得先 POST 拿 id、再 PUT，多一次往返，而且
「拿到 id 之前的那几秒里发生的事」要另想办法。uuid 由客户端生成则一步到位，
服务端只是把它当主键用；重复 PUT 同一个 id 就是覆盖，天然幂等。

**2. 保存失败不能挡住对话。**
`/v1/chat/completions` 本身不碰数据库，这是它能「Postgres 没起也能跑」的全部原因。
这里也不改那个性质：保存是**独立的第二次请求**，前端失败只 toast 一次、照常继续聊。
所以路由里没有 `session.begin()` 包住生成 —— 这本来也不该由它包。

错误语义：找不到会话 → 404 `conversation_not_found`；别的都是 500（数据库故障
不伪装成 4xx，否则前端会以为「用户操作有问题」而无意义地重试）。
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


#: 路径参数声明。写成模块级别名而不是每个函数各写一遍 —— `Path()` 出现在参数
#: 默认值里会被 ruff B008 判为「在定义时求值」，而 FastAPI 确实需要它在定义时
#: 存在。全仓统一的绕法就是 `Annotated[...]`，见 provider_routes.py:216。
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
                    # 数据库有 ck_chat_messages_role 保证只有 user/assistant，
                    # 但 ORM 那一列的类型是 str。cast 而不是放宽 schema：放宽
                    # 等于把一条真实约束从类型系统里删掉。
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
        # 空正文的助手消息要留（中止时的那半句），但**纯空白且没有 meta** 的
        # 消息没有任何信息量，存下来只会在侧栏预览里显示成一片空白。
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
        """侧栏重命名用。不重写消息，所以也不该走 PUT。"""
        conversation = await store.rename_conversation(
            session, conversation_id, title=payload.title.strip()
        )
        if conversation is None:
            raise ConversationNotFoundError(f"会话不存在: {conversation_id}")
        await session.commit()
        # 重命名只改了标题，条数/预览去数据库现取一次比在 Python 里算更可靠
        # （这次请求之前可能还有别的客户端刚存过消息）。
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

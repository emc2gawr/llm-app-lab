"""对话页的请求/响应模型。

消息只存 role / content / meta（前端 TurnMeta 原样快照，含 `incomplete`）；后端不解释、不改写，保存是全量覆盖，天然幂等。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

#: 单条消息正文上限：32K 字符，防有人往这个接口灌日志。
MAX_CONTENT_CHARS = 32_000

#: 一次保存最多 400 条（20 轮 × 2 的 10 倍余量）。
MAX_MESSAGES = 400

#: 标题上限 120 字（侧栏一行约 20 个汉字）。
MAX_TITLE_CHARS = 120

MessageRole = Literal["user", "assistant"]


class ChatMessageIn(BaseModel):
    """一条消息。`meta` 原样保管，后端不解析。"""

    model_config = ConfigDict(extra="forbid")

    role: MessageRole
    content: str = Field(max_length=MAX_CONTENT_CHARS, description="正文；空串会被丢弃")
    meta: dict[str, Any] | None = Field(
        default=None, description="前端 TurnMeta 快照（模式/耗时/token/模型/incomplete）"
    )


class ConversationSave(BaseModel):
    """`PUT` 的请求体：整段对话的全量快照；同一 id 重复 PUT 即覆盖，幂等。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        default="", max_length=MAX_TITLE_CHARS, description="会话标题；留空由前端兜底"
    )
    model: str | None = Field(
        default=None, max_length=128, description="这通对话用的模型（provider/name 全名）"
    )
    messages: list[ChatMessageIn] = Field(
        default_factory=list, max_length=MAX_MESSAGES, description="按时间正序"
    )


class ConversationPatch(BaseModel):
    """`PATCH` 的请求体：只改标题。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS, description="新标题")


class ConversationSummary(BaseModel):
    """列表里的一行；带 `preview` 免得侧栏逐行再发请求。"""

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    title: str
    model: str | None = None
    message_count: int = Field(description="消息条数（列表页不关心内容，只要个数）")
    preview: str = Field(default="", description="最后一条消息的前 80 字")
    created_at: datetime
    updated_at: datetime


class ConversationList(BaseModel):
    conversations: list[ConversationSummary]


class ConversationMessage(BaseModel):
    """读出来的一条消息；`id` 供前端做 key 与排障定位。"""

    model_config = ConfigDict(frozen=True)

    id: int
    role: MessageRole
    content: str
    meta: dict[str, Any] | None = None


class ConversationDetail(BaseModel):
    """`GET /v1/chat/conversations/{id}` 的响应：元信息 + 全部消息。"""

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    title: str
    model: str | None = None
    created_at: datetime
    updated_at: datetime
    messages: list[ConversationMessage]


class ConversationDeleted(BaseModel):
    deleted: uuid.UUID

"""W6.5 补 3：对话页的请求/响应模型。

三件事在这里定型：

1. **消息只存 role / content / meta**。`meta` 是前端 `TurnMeta` 的原样快照
   （模式、耗时、token、模型名、`incomplete` 标记）。后端不解释它、不改写它，
   只是替前端保管 —— 理由是这个功能的目标是「刷新后还能看到那次对话当时的样子」，
   而「当时的样子」包含「这条是中断的半句话」这种细节。把 meta 摊平成列会逼后端
   跟着前端字段一起变，而它其实没有立场关心这些。

2. **保存是全量覆盖，不是增量 append**。一次对话几十条消息，重写代价远小于维护
   「客户端已保存到第几条」这种增量游标；而且全量天然幂等，网络重试不会产生重复消息。

3. **title 由客户端给**。服务端不去猜「用第一个问题当标题」——那条规则属于展示层，
   改一次就要动后端；而客户端本来就有那第一句话。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

#: 单条消息正文上限。前端一次对话里最长的是模型回复，按 32K 字符封顶
#: （远大于任何单轮输出，纯粹是防「有人往这个接口灌日志」）。
MAX_CONTENT_CHARS = 32_000

#: 一次保存最多带多少条消息。20 轮 × 2 = 40，留 10 倍余量。
MAX_MESSAGES = 400

#: 标题长度上限。侧栏一行放得下约 20 个汉字，120 是给粘贴长标题留的余量。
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
    """`PUT` 的请求体：整段对话的全量快照。"""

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
    """列表里的一行。带 `preview` 是为了让侧栏不用为每一行再发一次请求。"""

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
    """读出来的一条消息。带 `id` 让前端能稳定 key，也方便排障时按 id 定位。"""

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

"""RAG 数据侧表结构（SQLAlchemy 2.0 typed ORM）：documents → chunks，另有 conversations / usage_events。

关键约束：chunks 的 page / chunk_index / content NOT NULL；embedding 可为 NULL（两阶段解耦）；content_hash 唯一。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from lab.core.errors import ConfigError
from lab.db.base import Base

#: 向量维度。这是 DDL 常量，不是运行时配置：改它 = 写迁移 + 重灌全部向量。
#: Settings.EMBEDDING_DIM 只用于启动时比对，绝不反向驱动 DDL。
EMBEDDING_DIM = 1024

#: documents.status 的状态机取值。写在这里是为了让代码和 DB 的 CHECK 用同一份清单。
DOC_STATUSES = ("pending", "parsing", "parsed", "indexed", "failed")

#: `chunks.kind` 的取值：正文 / 表格 / 演讲者备注。
#: 和 `DOC_STATUSES` 一样，代码与 DB 的 CHECK 共用这一份清单。
CHUNK_KINDS = ("text", "table", "notes")


def ensure_embedding_dim(configured: int) -> None:
    """启动期自检：配置维度必须与表结构一致（写入期才发现时，往往已经跑了几十分钟、烧了钱）。"""
    if configured != EMBEDDING_DIM:
        raise ConfigError(
            f"EMBEDDING_DIM={configured} 与表结构 vector({EMBEDDING_DIM}) 不一致",
            detail="换维度必须新增迁移并重灌全部向量，只改环境变量是不行的",
        )


class Document(Base):
    """一份原始文件。文件名 + 内容指纹 + 解析状态，不含正文（正文在 chunks 里）。"""

    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True),
        primary_key=True,
        # 主键由数据库生成：批量写入不需要先 SELECT，`INSERT ... RETURNING id` 在 Postgres 上是原子的。
        server_default=text("gen_random_uuid()"),
    )
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    # 格式标签（pdf / docx / pptx / image / txt ...）故意不加 DB CHECK：加格式就要写迁移；
    # 取值约束放在 Python 侧（`Literal[...]`），报错更早、更清楚。
    doc_type: Mapped[str] = mapped_column(Text, nullable=False)
    # 文件内容的 sha256（十六进制 64 字符）：用于去重、判断「文件改了没有」。
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    # 解析失败的原因；只存最后一条，不存历史 —— 排查细节去日志里捞。
    error: Mapped[str | None] = mapped_column(Text)
    # 各格式自己的额外信息（PDF producer、幻灯片尺寸、OCR 置信度……）。
    # 用 JSONB 而不是给每种格式加列：这些字段「查询不到就算了」，且格式会一直增加。
    meta: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    chunks: Mapped[list[Chunk]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        # passive_deletes=True：删除文档时让 DB 的 ON DELETE CASCADE 删切片，
        # 而不是先 SELECT 出所有切片再逐条 DELETE（上千切片 = 上千条语句）。
        passive_deletes=True,
    )

    __table_args__ = (
        UniqueConstraint("content_hash", name="uq_documents_content_hash"),
        CheckConstraint(
            "status in " + str(DOC_STATUSES).replace("[", "(").replace("]", ")"),
            name="status",
        ),
    )


class Chunk(Base):
    """一个切片。**这是整周唯一会被检索的表**，所以它的字段最需要克制。"""

    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    doc_id: Mapped[uuid.UUID] = mapped_column(
        # ondelete="CASCADE" 与关系上的 cascade 配套：删文档时切片跟着走，
        # 不会留下"孤儿向量"污染检索结果。
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    # 切片在文档内的顺序：既是排序依据，也是「上下文扩展」（取相邻块）的依据。
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 页码，从 1 开始。**NOT NULL 是本周最重要的一条约束**，见模块 docstring。
    page: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 块类型：正文 / 表格 / 演讲者备注。表格里的数字必须整块给模型（不能被切散），
    #: PPT 备注不能混进同一片，D4 靠它决定切法。
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="text")
    # 所在章节标题（面包屑）；允许 NULL：封面、附录尾确实不属于任何标题。
    section: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # token 数：算成本、校验 chunk_size 是否达标，也是 embedding 计费的依据。
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # 切片内容指纹：embedding 的重试缓存键（同一段文字算过就不再算）。
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # 允许 NULL：解析和向量化是两个阶段，见模块 docstring。
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    meta: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    document: Mapped[Document] = relationship(back_populates="chunks")

    # 索引只有两个：(doc_id, chunk_index) 唯一（防重复灌库 + 按文档取切片，所以不再单独给 doc_id 建索引）；
    # embedding 的 HNSW（余弦距离对应 `<=>` 操作符）。
    __table_args__ = (
        UniqueConstraint("doc_id", "chunk_index", name="uq_chunks_doc_id_chunk_index"),
        CheckConstraint("page >= 1", name="page_positive"),
        CheckConstraint("chunk_index >= 0", name="chunk_index_non_negative"),
        CheckConstraint("token_count > 0", name="token_count_positive"),
        CheckConstraint(
            "kind in " + str(CHUNK_KINDS).replace("[", "(").replace("]", ")"),
            name="kind",
        ),
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            # m / ef_construction 用 pgvector 默认值：数据量万级，调参收益小于调参成本。
            postgresql_with={"m": 16, "ef_construction": 64},
        ),
    )


#: `conversations.intent` 的取值，与迁移里的 CHECK 保持一致。
CONVERSATION_INTENTS = ("knowledge", "chat", "tool")


class Conversation(Base):
    """多轮问答落点：一轮一行，`session_id` 串起同一通对话，
    `turn_index` 定序。
    """

    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str | None] = mapped_column(Text)
    # 用了哪些切片：存快照而不是外键，保证答案当时的「依据」能原样复现。
    citations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    # 会话 id：同一通对话的所有轮次共用一个值。默认空串是为了让迁移能安全加 NOT NULL 列。
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    # 轮次序号：同一毫秒写入时靠它定序（created_at 精度不够稳定）。
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # 改写后的问题：badcase 复盘第一个要看"是检索错，还是改写先把问题带歪"。
    rewritten_question: Mapped[str | None] = mapped_column(Text)
    # 意图：规则分流结果落库，才能统计"多少提问根本不该检索"。
    intent: Mapped[str] = mapped_column(String(16), nullable=False, server_default="knowledge")
    # 这一轮是拒答还是作答：拒答率要靠它算，不落库没法统计。
    abstained: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_conversations_session_created", "session_id", "created_at"),
        CheckConstraint("turn_index >= 0", name="turn_index_non_negative"),
        CheckConstraint(
            "intent in " + str(CONVERSATION_INTENTS).replace("[", "(").replace("]", ")"),
            name="intent",
        ),
    )


class UsageEvent(Base):
    """记账落点：日志会轮转、metrics 只有聚合值，需要一行一行的事件。"""

    __tablename__ = "usage_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # 关联一次 HTTP 请求；允许 NULL：CLI 和批处理任务没有 request_id。
    request_id: Mapped[str | None] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cached_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # Numeric 而不是 float：钱不能有二进制浮点累计误差。
    # 精度 14,8：单次调用可能是 $0.0000312，8 位小数够存，14 位整数部分够存一整年的账。
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(14, 8), nullable=False, server_default="0")
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        # 两个查询方向：「最近花了多少」（按时间倒序）与「每个模型多少」（按 model 分组）。
        Index("ix_usage_events_created_at", "created_at"),
        Index("ix_usage_events_model", "model"),
    )


#: `chunk_terms.term` 的列宽上限。必须与 `lab.rag.lexical.tokenizer.MAX_TOKEN_LEN` 一致：
#: 两边不一致时，超长词条会被数据库拒掉或截断，而查询侧仍按长词匹配，召回静默变差。
MAX_TERM_LEN = 40


class ChunkTerm(Base):
    """关键词索引：`(chunk_id, term) -> tf`，BM25 地基（tf 在这张表，df 靠 group by term，文档长度用 `chunks.token_count`）。

    分词口径必须与 `lab.rag.lexical.tokenizer.tokenize()` 完全一致：对不上时召回率直接为零，而且**不会报错**。
    """

    __tablename__ = "chunk_terms"

    #: 级联删除挂在 chunks 上：删文档 → 删切片 → 删词频，一路 CASCADE。
    chunk_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True
    )
    #: 词条。CJK 是 bigram（最长 2 个字符），拉丁词按字母数字切，统一上限 MAX_TERM_LEN。
    term: Mapped[str] = mapped_column(String(MAX_TERM_LEN), primary_key=True)
    #: 该词条在这个切片里的出现次数。BM25 里 tf 越大分越高，但被 k1 压出饱和。
    tf: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        # 查询永远是 `term IN (...)` 再聚合，所以要 (term) 上的索引；按文档清理走主键前缀。
        Index("ix_chunk_terms_term", "term"),
        CheckConstraint("tf > 0", name="tf_positive"),
    )


#: `chat_messages.role` 的取值，和迁移里的 CHECK 保持一致。
CHAT_MESSAGE_ROLES = ("user", "assistant")


class ChatConversation(Base):
    """对话页的一通对话（Web UI 的「对话」tab 用，与 `conversations` 表无关）。

    `title` 由客户端给（展示层决定），`model` 记录这通对话用的模型名（排障第一要看的东西）。
    """

    __tablename__ = "chat_conversations"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    title: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    model: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # `updated_at` 不用 `onupdate=func.now()`：保存是「删光重写」的一次显式事务，由那一步自己 set。
    # 隐式钩子在 `session.execute(update(...))` 上路一律不生效，是「不报错也不工作」的坏。
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        # 侧栏按最近更新倒序取前 N 条，这条索引直接服务那一个查询。
        Index("ix_chat_conversations_updated_at", "updated_at"),
    )


class ChatMessage(Base):
    """一条消息。`meta` 是前端 `TurnMeta` 的原样快照，后端不解释。

    `content` 允许空串：流式首字未到就被中止时会留下一条空助手消息（`meta.incomplete=true`），
    「存在但没有正文」与「不存在」是两件事，后者会让前端把中断位置记错。
    """

    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("chat_conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        # 读一个会话的全部消息永远是 `where conversation_id = ? order by id`；复合索引让定位 + 排序一次走完。
        Index("ix_chat_messages_conversation_id_id", "conversation_id", "id"),
        CheckConstraint(
            "role in " + str(CHAT_MESSAGE_ROLES).replace("[", "(").replace("]", ")"),
            name="role",
        ),
    )

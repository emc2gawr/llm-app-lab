"""W4-D1：RAG 数据侧的表结构（SQLAlchemy 2.0 typed ORM）。

四张表，一条主线：

    documents（一份原始文件一行）
        │ 1
        │
        │ n
    chunks（一个切片一行：content + 1024 维向量 + 页码等可溯源元数据）

    conversations  W5 多轮问答的占位表，W4 只建不写
    usage_events   W3 记账的落点（W3 只写日志，这里补表，属于还债）

设计上真正重要的不是「有几张表」，而是三条约束，它们把课程要求变成数据库拦得住的东西：

1. `chunks.page` / `chunk_index` / `content` 全部 NOT NULL
   → 课程要求「元数据完整到页码」。写成 NOT NULL 之后，D2/D3 只要有一处忘了传页码，
     插入直接失败，不可能「悄悄丢页码，到 D6 才发现在引用一个指不到原文的片段」。
2. `chunks.embedding` 允许 NULL
   → 让「解析入库」和「向量化」两个阶段解耦。D5 中途断网，已解析的切片留在库里，
     重跑只补向量，不用重新解析 PDF。
3. `documents.content_hash` 唯一
   → 同一份文件重复上传不会产生两份向量，也就不会让 top-k 里出现两条一模一样的片段。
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

#: 向量维度。这是 **DDL 常量**，不是运行时配置。
#:
#: 它被写进 `chunks.embedding` 的列类型里，改它 = 改表 = 写迁移 + 重灌全部向量。
#: 所以 Settings.EMBEDDING_DIM 只允许「用于启动时比对」，绝不允许反过来驱动 DDL ——
#: 否则「改个环境变量就重启」这种最轻松的操作，会在最贵的地方爆炸。
EMBEDDING_DIM = 1024

#: documents.status 的状态机取值。写在这里是为了让代码和 DB 的 CHECK 用同一份清单。
DOC_STATUSES = ("pending", "parsing", "parsed", "indexed", "failed")

#: `chunks.kind` 的取值：正文 / 表格 / 演讲者备注。
#: 和 `DOC_STATUSES` 一样，代码与 DB 的 CHECK 共用这一份清单。
CHUNK_KINDS = ("text", "table", "notes")


def ensure_embedding_dim(configured: int) -> None:
    """启动期自检：配置的维度必须和表结构一致。

    为什么放在启动期而不是写入期：
        维度不一致时，数据库报的是 `expected 1024 dimensions, not 768`，
        而这时 D5 往往已经跑了几十分钟、烧了钱。启动时炸，成本是 0。
    """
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
        # 主键由数据库生成：D5 的批量写入不需要先 SELECT 一次拿 id，
        # 而且 `INSERT ... RETURNING id` 在 Postgres 上是原子的。
        server_default=text("gen_random_uuid()"),
    )
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    # 格式标签（pdf / docx / pptx / image / txt ...）。
    # 故意 **不加** DB CHECK：D2 一开始只支持三种，后面加格式就要写迁移，不值。
    # 取值约束放在 Python 侧（`Literal[...]`），报错更早、更清楚。
    doc_type: Mapped[str] = mapped_column(Text, nullable=False)
    # 文件内容的 sha256（十六进制 64 字符）。用途是两个：去重、判断"文件改了没有"。
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    # 解析失败的原因。只存最后一条，不存历史——排查细节去日志里捞。
    error: Mapped[str | None] = mapped_column(Text)
    # 各格式自己的额外信息（PDF 的 producer、PPT 的幻灯片尺寸、OCR 的置信度……）。
    # 用 JSONB 而不是给每种格式加列：这些字段是"查询不到就算了"的性质，
    # 且格式会一直增加。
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
        # passive_deletes=True：删除文档时让 DB 的 ON DELETE CASCADE 去删切片，
        # 而不是 SQLAlchemy 先 SELECT 出所有切片再一条条 DELETE。
        # 一份 500 页的 PDF 有上千切片，这个差别是「一条语句」和「一千条语句」。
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
    # 切片在文档内的顺序。既是排序依据，也是"上下文扩展"（D6 取相邻块）的依据。
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 页码，从 1 开始。**NOT NULL 是本周最重要的一条约束**，见模块 docstring。
    page: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 块类型：正文 / 表格 / 演讲者备注（D3 的 `w4_0002` 迁移加的列）。
    #: 它不是「给前端看的标签」：表格里的数字必须整块给模型（不能被切散），
    #: PPT 备注是正文之外的额外素材（不能混进同一片），D4 靠它决定切法。
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="text")
    # 所在章节标题（面包屑形式，如 "第 2 章 > 2.3 向量索引"）。
    # 允许 NULL：技术文档里确实存在不属于任何标题的文字（封面、附录尾）。
    section: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # token 数：用来算成本、校验 chunk_size 是否达标，也是 embedding 计费的依据。
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # 切片内容指纹：D5 的重试缓存键（同一段文字算过就不再算）。
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # 允许 NULL：解析和向量化是两个阶段，见模块 docstring 第 2 条。
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    meta: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    document: Mapped[Document] = relationship(back_populates="chunks")

    # 关于索引，只有两个，别再多：
    # 1. (doc_id, chunk_index) 唯一 —— 既防重复灌库，又是"按文档取切片"的索引，
    #    所以 **不需要** 再单独给 doc_id 建索引（那样只是白占空间）。
    # 2. embedding 的 HNSW —— 检索用的。余弦距离对应查询里的 `<=>` 操作符。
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
            # m / ef_construction 用 pgvector 的默认值。调大能提召回，但建索引更慢、
            # 内存更贵；W4 数据量在万级，调参收益小于调参成本（见 decisions-w4 §D4）。
            postgresql_with={"m": 16, "ef_construction": 64},
        ),
    )


#: `conversations.intent` 的取值，和迁移里的 CHECK 保持一致。
CONVERSATION_INTENTS = ("knowledge", "chat", "tool")


class Conversation(Base):
    """W5 多轮问答的落点（W4 只建表，D5 才开始写）。

    一轮一行：`session_id` 串起同一通对话，`turn_index` 定序，
    `rewritten_question` 记录"模型实际拿哪个问题去检索的"，`abstained` 记录这轮是拒答还是作答。
    """

    __tablename__ = "conversations"

    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str | None] = mapped_column(Text)
    # 用了哪些切片：形如 [{"chunk_id": 12, "doc_id": "...", "page": 7, "score": 0.83}]。
    # 存快照而不是外键：答案当时的"依据"必须能原样复现，哪怕后来切片被重新切过。
    citations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    # --- W5-D5：多轮会话 ---
    # 会话 id：同一通对话的所有轮次共用一个值。默认空串是为了让迁移能安全加 NOT NULL 列。
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    # 轮次序号：同一毫秒写入时靠它定序（created_at 精度不够稳定）。
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # 改写后的问题：badcase 复盘第一个要看"是检索错，还是改写先把问题带歪"。
    rewritten_question: Mapped[str | None] = mapped_column(Text)
    # 意图：规则分流结果落库，才能统计"多少提问根本不该检索"。
    intent: Mapped[str] = mapped_column(String(16), nullable=False, server_default="knowledge")
    # 这一轮是拒答还是作答：拒答率是 W6 的核心指标，不落库没法算。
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
    """W3 的记账落点。

    W3 把 token 和成本写在 JSON 日志和 metrics 里 —— 日志会被轮转，metrics 只有聚合值。
    "W4 花了多少钱"这种问题，需要一行一行的事件，所以补这张表。
    """

    __tablename__ = "usage_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # 关联一次 HTTP 请求。允许 NULL：CLI 和批处理任务没有 request_id。
    request_id: Mapped[str | None] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cached_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # Numeric 而不是 float：钱不能有二进制浮点的累计误差。
    # 精度 14,8：单次调用可能是 $0.0000312，8 位小数够存，14 位整数部分够存一整年的账。
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(14, 8), nullable=False, server_default="0")
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        # 两个查询方向：「最近花了多少」（按时间倒序）和「每个模型多少」（按 model 分组）。
        Index("ix_usage_events_created_at", "created_at"),
        Index("ix_usage_events_model", "model"),
    )


#: `chunk_terms.term` 的列宽上限。必须与 `lab.rag.lexical.tokenizer.MAX_TOKEN_LEN` 一致：
#: 两边不一致时，超长词条会被数据库拒掉或截断，而查询侧仍按长词匹配，召回静默变差。
MAX_TERM_LEN = 40


class ChunkTerm(Base):
    """关键词索引：`(chunk_id, term) -> tf`。W5 的 BM25 地基。

    它不存向量、不存原文，只存"哪个切片里某个词出现了几次"。BM25 需要三样东西：
    `tf`（这张表）、`df`（`group by term` 聚出来）、文档长度（`chunks.token_count`）。

    分词口径必须和 `lab.rag.lexical.tokenizer.tokenize()` 完全一致。两边不一致时
    查询词与索引词对不上，召回率直接为零，而且**不会报错**——这是检索系统里最隐蔽的坏。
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
        # 查询永远是 `term IN (...)` 再聚合，所以要 (term) 上的索引；
        # 按文档清理与级联删除走主键前缀 (chunk_id, ...)。
        Index("ix_chunk_terms_term", "term"),
        CheckConstraint("tf > 0", name="tf_positive"),
    )


#: `chat_messages.role` 的取值，和迁移里的 CHECK 保持一致。
CHAT_MESSAGE_ROLES = ("user", "assistant")


class ChatConversation(Base):
    """对话页的一通对话（Web UI 的「对话」tab 用，与 `conversations` 表无关）。

    `title` 由客户端给、`model` 记录这通对话用的模型名：前者是展示层的决定
    （「用第一个问题当标题」这条规则改一次就要动后端，不值得），后者是排障时
    第一个要看的东西（「为什么这次答得差」有一半是「根本不是同一个模型」）。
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
    # `updated_at` 不用 `onupdate=func.now()`：保存是「删光重写」的一次显式事务，
    # 由那一步自己 set，比依赖 ORM 的隐式钩子更好推理（隐式钩子在
    # `session.execute(update(...))` 这条路上一律不生效，那种 bug 很难发现）。
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        # 侧栏按最近更新倒序取前 N 条，这条索引直接服务那一个查询。
        Index("ix_chat_conversations_updated_at", "updated_at"),
    )


class ChatMessage(Base):
    """一条消息。`meta` 是前端 `TurnMeta` 的原样快照，后端不解释。

    `content` 允许空串：流式首字未到就被中止时会留下一条空助手消息
    （前端用 `meta.incomplete=true` 标出来）。写成 NOT NULL 但允许 `''`
    是有意的 —— 「这条消息存在但没有正文」和「这条消息不存在」是两件事，
    后者会让前端把中断位置记错。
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
        # 读一个会话的全部消息永远是 `where conversation_id = ? order by id`。
        # 复合索引让「定位 + 排序」一次走完，不用额外的 sort 节点。
        Index("ix_chat_messages_conversation_id_id", "conversation_id", "id"),
        CheckConstraint(
            "role in " + str(CHAT_MESSAGE_ROLES).replace("[", "(").replace("]", ")"),
            name="role",
        ),
    )

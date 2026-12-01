"""`/v1/ask` 的请求/响应模型。

`answer` 只放模型文本（含 `[n]`），`citations` 由后端反查 `[n]` 生成，前端点引用只读它、不解析正文。
"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from lab.api.rag_schemas import RerankMeta
from lab.api.schemas import UsageOut

RetrievalMode = Literal["vector", "bm25", "hybrid"]


class AskRequest(BaseModel):
    """一个知识库问答请求。"""

    question: str = Field(min_length=1, max_length=500, description="用户问题")
    top_k: int | None = Field(
        default=None,
        ge=1,
        le=20,
        description="送进生成上下文的最多片段数；不传则用配置里的 TOP_K",
    )
    mode: Literal["vector", "bm25", "hybrid"] = Field(
        default="hybrid", description="检索模式：向量 / 关键词 / 混合（RRF）"
    )
    rerank: bool = Field(default=True, description="是否对候选做精排")
    session_id: str | None = Field(
        default=None,
        max_length=64,
        description="会话 id；同一通对话里保持不变。不传则服务端生成并在响应里返回",
    )
    model: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "生成段用的模型（`provider/name` 全名，见 GET /v1/models）；不传则用默认模型。"
            "只影响生成，不会改变检索用的 embedding 模型 —— 库里的向量是入库时那个模型算的，"
            "请求时换模型只会得到噪声排序"
        ),
    )


class AskCitationOut(BaseModel):
    """一条引用：文件名 + 页码 + 原文片段，够前端直接定位。"""

    model_config = ConfigDict(frozen=True)

    index: int = Field(description="答案里的编号，对应 [n]")
    chunk_id: int = Field(description="切片 id，可用于二次查看上下文")
    document_id: uuid.UUID = Field(description="文档 id")
    filename: str = Field(description="文件名")
    doc_type: str = Field(description="文档类型")
    page: int = Field(description="页码（从 1 开始）")
    section: str | None = Field(default=None, description="章节路径")
    quote: str = Field(description="原文片段（已压空白、截断）")
    distance: float | None = Field(default=None, description="余弦距离；BM25 命中为 null")


class AskResponse(BaseModel):
    """一次问答的完整结果。"""

    model_config = ConfigDict(frozen=True)

    question: str
    answer: str = Field(description="模型作答文本，含 [n] 引用标记")
    abstained: bool = Field(description="true 表示因低置信拒答，没有调用模型")
    reason: str | None = Field(default=None, description="拒答原因 / 降级说明")
    citations: list[AskCitationOut] = Field(default_factory=list)
    invalid_citations: list[int] = Field(
        default_factory=list, description="答案里出现但越界的编号（模型乱指的信号）"
    )
    uncited: bool = Field(default=False, description="作答了但一个有效引用都没有")
    no_evidence: bool = Field(
        default=False,
        description="答案正文自陈没有依据（第二拒答信号）；答案与引用仍保留",
    )
    usage: UsageOut
    model: str
    provider: str
    embedding_model: str | None = Field(
        default=None,
        description="检索段用的 embedding 模型；mode=bm25 时为 null（那次没有向量化）",
    )
    mode: Literal["vector", "bm25", "hybrid"]
    rerank: RerankMeta | None = None
    took_ms: float = Field(description="端到端耗时（检索 + 精排 + 生成）")
    session_id: str = Field(description="本次会话 id（请求没带则由服务端生成）")
    turn_index: int = Field(default=0, description="这一轮在会话里的序号（从 0 开始）")
    intent: str = Field(default="knowledge", description="知识问题 knowledge / 寒暄 chat")
    rewritten_question: str | None = Field(
        default=None, description="实际送去检索的问题（改写过才有值）"
    )

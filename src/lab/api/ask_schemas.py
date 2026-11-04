"""W5-D4：`/v1/ask` 的请求/响应模型。

响应刻意把"答案"与"引用"分开：`answer` 里只有模型写的文本（含 `[n]`），
`citations` 是后端拿 `[n]` 反查命中生成的定位信息。前端点开引用只要读 `citations`，
不需要去解析 `answer` 里的标记。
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
    top_k: int = Field(default=5, ge=1, le=20, description="送进生成上下文的最多片段数")
    mode: Literal["vector", "bm25", "hybrid"] = Field(
        default="hybrid", description="检索模式：向量 / 关键词 / 混合（RRF）"
    )
    rerank: bool = Field(default=True, description="是否对候选做精排")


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
    usage: UsageOut
    model: str
    provider: str
    mode: Literal["vector", "bm25", "hybrid"]
    rerank: RerankMeta | None = None
    took_ms: float = Field(description="端到端耗时（检索 + 精排 + 生成）")

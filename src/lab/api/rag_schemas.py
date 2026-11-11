"""W4-D6：文档上传与检索的响应模型。

响应模型单独一个文件，而不是塞进 `api/schemas.py`：
- `schemas.py` 是 W2 的聊天/抽取契约，改动它要连带看 `test_api.py` 和流式测试；
- RAG 的响应还会被 D6 下半的调试页（`page.py` 里的 JS）直接消费，
  字段就是前端契约，放在一起方便一眼看全。

`distance` 与 `score` 同时返回不是冗余：`distance` 是 pgvector 的原始输出，
排查"为什么这条排第一"时看它；`score` 是给界面排序/进度条用的相似度。
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DocumentOut(BaseModel):
    """`POST /v1/documents` 的结果。

    `created=false` 表示"内容哈希已存在，跳过"，此时 `chunk_count` 是 0、
    `document_id` 指向库里已有的那条文档 —— 客户端不用区分"新建/已存在"
    就能拿到 id 去查询。
    """

    model_config = ConfigDict(frozen=True)

    document_id: uuid.UUID = Field(description="文档 id（重复上传时是已有文档的 id）")
    filename: str = Field(description="落盘用的安全文件名")
    doc_type: str = Field(description="解析器类型：pdf / docx / pptx / image")
    page_count: int = Field(description="页数（Word 是虚拟页，见 D12）")
    chunk_count: int = Field(description="本次写入的切片数；跳过时为 0")
    status: str = Field(description="文档状态：indexed / skipped")
    created: bool = Field(description="是否新建；false 表示内容哈希重复被跳过")
    embedded_count: int = Field(description="本次新算的向量条数")
    reused_count: int = Field(description="本次复用已有向量（缓存或库里）的条数")
    took_ms: int = Field(description="本次请求耗时（毫秒）")


class SearchHitOut(BaseModel):
    """一条命中：内容 + 溯源 + 距离。"""

    model_config = ConfigDict(frozen=True)

    chunk_id: int = Field(description="chunks.id")
    document_id: uuid.UUID = Field(description="所属文档 id")
    filename: str = Field(description="原始文件名（落盘名）")
    doc_type: str = Field(description="pdf / docx / pptx / image")
    page: int = Field(description="页码，1-based（D1 的 NOT NULL 约束）")
    section: str | None = Field(default=None, description="标题面包屑，如 '第三章 > 3.2 模型'")
    kind: str = Field(description="切片类型：text / table / notes")
    content: str = Field(description="切片正文（Markdown 表格也在这里）")
    distance: float | None = Field(
        default=None, description="余弦距离，越小越像；纯 BM25 命中时为 null"
    )
    score: float = Field(
        description="排序分：vector=1-distance；bm25=BM25 原始分；hybrid=RRF 分（跨模式不可比）"
    )
    vector_rank: int | None = Field(default=None, description="在向量通道里的名次（从 1 起）")
    lexical_rank: int | None = Field(default=None, description="在 BM25 通道里的名次（从 1 起）")
    matched_by: str = Field(default="vector", description="被哪一路召回：vector / bm25 / both")
    rerank_score: float | None = Field(
        default=None, description="qwen3-rerank 的相关性分；只在本次请求内可比"
    )


class RerankMeta(BaseModel):
    """精排元信息。`applied=false` 时 `reason` 说明为什么没生效（降级不报错）。"""

    model_config = ConfigDict(frozen=True)

    applied: bool = Field(description="是否真正做了精排")
    model: str | None = Field(
        default=None,
        description="实际调用的重排模型名；未生效时为 null（没走完一轮）",
    )
    candidates: int = Field(description="送进重排的候选条数")
    took_ms: float = Field(description="重排调用耗时（毫秒）")
    tokens: int = Field(description="本次重排消耗的 token 数")
    overlap: float = Field(description="重排后 top_n 仍属于原 top_n 的比例")
    reason: str | None = Field(default=None, description="未生效的原因")


class SearchResponse(BaseModel):
    """`GET /v1/search` 的结果。

    `model` / `provider` / `dim` 回显是刻意留的：换了 embedding 模型之后
    "同一个 query 结果差很多"，第一件要确认的事就是这次用的是哪个模型、
    多少维 —— 这两个数字必须出现在响应里，而不是只写在日志里。

    `model` 之所以可空：`mode=bm25` 根本不调用 embedding（省掉一次网络往返），
    此时回一个模型名是在说谎。前端按 null 显示「未使用向量检索」。
    """

    model_config = ConfigDict(frozen=True)

    query: str = Field(description="原始查询文本")
    top_k: int = Field(description="请求的条数")
    model: str | None = Field(
        default=None,
        description="embedding 模型名；mode=bm25 时为 null（那次请求没有向量化）",
    )
    provider: str = Field(description="embedding 提供方：api / hash / local")
    mode: str = Field(default="vector", description="检索模式：vector / bm25 / hybrid")
    dim: int = Field(description="查询向量维度")
    took_ms: int = Field(description="嵌入 + 检索总耗时（毫秒）")
    hits: list[SearchHitOut] = Field(default_factory=list, description="命中的切片，按距离升序")
    rerank: RerankMeta | None = Field(
        default=None, description="精排信息；请求 rerank=false 时为 null"
    )


class IndexInfoResponse(BaseModel):
    """`GET /v1/index-info` 的结果：索引与精排**当前**配置的是哪个模型。

    与 `SearchResponse` 的 `model` / `provider` / `dim` 重复是有意的：那几个字段
    只在「这次真的检索了一次」之后才有值，而这个端点要能在一次检索都没发生时
    就把配置说清楚 —— 检索页的空状态下也要能显示「你现在的向量是谁算的」。

    字段名带 `embedding_` 前缀而不是复用 `model` / `provider`：这个响应里
    同时有 embedding 与 rerank 两套模型，裸名会让读的人分不清说的是哪一个。
    """

    model_config = ConfigDict(frozen=True)

    embedding_provider: str = Field(description="embedding 提供方：api / local / hash")
    embedding_model: str = Field(description="embedding 模型名（真正会被调用的那个）")
    dim: int = Field(description="向量维度；与 chunks.embedding 的列宽一致")
    rerank_enabled: bool = Field(description="是否开启精排（对应 RERANK_ENABLED）")
    rerank_provider: str | None = Field(
        default=None, description="重排提供方：api / local；关掉精排时为 null"
    )
    rerank_model: str | None = Field(default=None, description="重排模型名；关掉精排时为 null")


def hit_to_out(hit: Any) -> SearchHitOut:
    """把 `rag.search.SearchHit` 转成响应模型。

    用鸭子类型而不是 `isinstance` 检查：这个函数唯一的约束是"有这些属性"，
    测试里传假对象（不构造真 dataclass）也能用。
    """
    return SearchHitOut(
        chunk_id=hit.chunk_id,
        document_id=hit.document_id,
        filename=hit.filename,
        doc_type=hit.doc_type,
        page=hit.page,
        section=hit.section,
        kind=hit.kind,
        content=hit.content,
        distance=hit.distance,
        score=hit.score,
        vector_rank=getattr(hit, "vector_rank", None),
        lexical_rank=getattr(hit, "lexical_rank", None),
        matched_by=getattr(hit, "matched_by", "vector"),
        rerank_score=getattr(hit, "rerank_score", None),
    )

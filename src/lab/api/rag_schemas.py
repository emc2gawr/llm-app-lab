"""文档上传与检索的响应模型；`distance`（pgvector 原始值）与 `score`（界面排序用）并存。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DocumentOut(BaseModel):
    """`created=false` 表示内容哈希已存在、跳过；`document_id` 指向库里已有那条。"""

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


class DocumentListItem(BaseModel):
    """列表一行；`display_name` 去掉内容寻址前缀（只在确实匹配时剥，否则会截断 `arxiv-...`）。"""

    model_config = ConfigDict(frozen=True)

    document_id: uuid.UUID = Field(description="documents.id")
    filename: str = Field(description="落盘文件名（含内容寻址前缀，删磁盘文件要用它）")
    display_name: str = Field(description="给人看的文件名（已去掉内容寻址前缀）")
    suffix: str = Field(description="文件后缀名，小写不含点：pdf / docx / pptx / png")
    size_bytes: int | None = Field(
        default=None,
        description="磁盘上的文件大小；原文件已不在 data/uploads/ 时为 null（界面显示「—」）",
    )
    page_count: int = Field(description="页数；尚未解析完的文档为 0")
    chunk_count: int = Field(description="切片数；0 表示这份文档检索不到任何内容")
    status: str = Field(description="pending / parsing / parsed / indexed / failed")
    created_at: datetime = Field(description="入库时间")


class DocumentList(BaseModel):
    """包一层 `documents`：将来加 `total` / `next_cursor` 不用改响应形状。"""

    model_config = ConfigDict(frozen=True)

    documents: list[DocumentListItem]
    total: int = Field(description="库里文档总数（不是本次返回的条数）")


class DocumentDeleted(BaseModel):
    """删除结果；磁盘原文件**刻意保留** —— 删除语义是「不再被检索到」，不是销毁原件。"""

    model_config = ConfigDict(frozen=True)

    deleted: uuid.UUID
    deleted_chunks: int = Field(description="连带删除的切片数（词频行由 DB 级联再删）")


class SearchHitOut(BaseModel):
    """一条命中：内容 + 溯源 + 距离。"""

    model_config = ConfigDict(frozen=True)

    chunk_id: int = Field(description="chunks.id")
    document_id: uuid.UUID = Field(description="所属文档 id")
    filename: str = Field(description="原始文件名（落盘名）")
    doc_type: str = Field(description="pdf / docx / pptx / image")
    page: int = Field(description="页码，1-based（D1 的 NOT NULL 约束）")
    chunk_index: int = Field(default=0, description="切片在文档内的序号（0 起）")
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
    """`model` / `provider` / `dim` 回显用于排查；`mode=bm25` 时为 null（这次没用向量检索）。"""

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
    """索引与精排当前配置；字段带 `embedding_` 前缀，区分响应里的两套模型。"""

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
    """把 `SearchHit` 转成响应模型；用鸭子类型，测试可传假对象。"""
    return SearchHitOut(
        chunk_id=hit.chunk_id,
        document_id=hit.document_id,
        filename=hit.filename,
        doc_type=hit.doc_type,
        page=hit.page,
        chunk_index=getattr(hit, "chunk_index", 0),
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

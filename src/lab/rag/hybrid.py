"""混合检索：向量召回 + BM25 召回，用 RRF 融合；`mode` 取 vector / bm25 / hybrid。

两路失败模式互补（向量强在换个说法、BM25 强在专有名词），分数量纲不同所以只用排名融合。
`score` 的含义随 `mode` 变化（hybrid 是 RRF 分、bm25 是原始分），跨模式不可比。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from lab.rag.embedding.base import EmbeddingIdentity
from lab.rag.lexical import BM25Params, LexicalHit, bm25_search
from lab.rag.search import SearchHit, search_chunks

#: 三种检索模式。`Literal` 给 FastAPI 用，`RETRIEVAL_MODES` 给校验和文档用。
RetrievalMode = Literal["vector", "bm25", "hybrid"]

RETRIEVAL_MODES: Final[tuple[str, ...]] = ("vector", "bm25", "hybrid")

#: 默认模式：混合。
DEFAULT_MODE: Final[str] = "hybrid"

#: RRF 的平滑常数，来自原论文的经验值 60。
DEFAULT_RRF_K: Final[int] = 60

#: `matched_by` 的三种取值：这条命中的来源。
MATCHED_VECTOR: Final[str] = "vector"
MATCHED_LEXICAL: Final[str] = "bm25"
MATCHED_BOTH: Final[str] = "both"


@dataclass(frozen=True, slots=True)
class HybridHit:
    """一条融合后的命中：`SearchHit` 与 `LexicalHit` 字段的并集。

    `distance` 只有向量通道才有（纯 BM25 命中为 None）；`vector_rank` / `lexical_rank`
    是各路原始名次。
    """

    chunk_id: int
    document_id: uuid.UUID
    filename: str
    doc_type: str
    page: int
    section: str | None
    kind: str
    content: str
    score: float
    distance: float | None = None
    vector_rank: int | None = None
    lexical_rank: int | None = None
    #: 精排分（没有精排时是 None）。
    rerank_score: float | None = None
    #: 切片在文档里的序号，用于把同一处的相邻切片排在相邻位置。
    chunk_index: int = 0

    @property
    def matched_by(self) -> str:
        """这条命中被哪一路召回（`vector` / `bm25` / `both`）。"""
        if self.vector_rank is not None and self.lexical_rank is not None:
            return MATCHED_BOTH
        if self.vector_rank is not None:
            return MATCHED_VECTOR
        return MATCHED_LEXICAL


def validate_mode(mode: str) -> str:
    """校验检索模式，返回规范化后的值。"""
    if mode not in RETRIEVAL_MODES:
        raise ValueError(f"未知的检索模式：{mode!r}（可选 {' / '.join(RETRIEVAL_MODES)}）")
    return mode


def candidate_pool(top_k: int) -> int:
    """融合前每一路各召回多少条（`max(4 * top_k, 20)`）。

    候选必须远多于最终结果，两路才有交换名次的空间；池子越大 BM25 越慢。
    """
    if top_k <= 0:
        raise ValueError(f"top_k 必须是正数，收到 {top_k}")
    return max(4 * top_k, 20)


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[int]],
    *,
    k: int = DEFAULT_RRF_K,
) -> dict[int, float]:
    """RRF：把若干「按名次排好的 id 列表」融合成 `id -> 分数`。

    公式 `score(d) = Σ_i 1 / (k + rank_i(d))`，`rank` 从 1 开始；`k` 越大名次差异越平。
    同一 id 在同一路里重复只算一次。
    """
    if k <= 0:
        raise ValueError(f"k 必须是正数，收到 {k}")
    scores: dict[int, float] = {}
    for ranking in rankings:
        seen: set[int] = set()
        for rank, chunk_id in enumerate(ranking, start=1):
            if chunk_id in seen:
                continue
            seen.add(chunk_id)
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return scores


def _from_search_hit(hit: SearchHit, rank: int) -> HybridHit:
    return HybridHit(
        chunk_id=hit.chunk_id,
        document_id=hit.document_id,
        filename=hit.filename,
        doc_type=hit.doc_type,
        page=hit.page,
        section=hit.section,
        kind=hit.kind,
        content=hit.content,
        score=hit.score,
        distance=hit.distance,
        vector_rank=rank,
        chunk_index=hit.chunk_index,
    )


def _from_lexical_hit(hit: LexicalHit, rank: int) -> HybridHit:
    return HybridHit(
        chunk_id=hit.chunk_id,
        document_id=hit.document_id,
        filename=hit.filename,
        doc_type=hit.doc_type,
        page=hit.page,
        section=hit.section,
        kind=hit.kind,
        content=hit.content,
        score=hit.score,
        distance=None,
        lexical_rank=rank,
        chunk_index=hit.chunk_index,
    )


def _fuse(
    vector_hits: Sequence[SearchHit],
    lexical_hits: Sequence[LexicalHit],
    *,
    top_k: int,
    rrf_k: int,
) -> list[HybridHit]:
    """把两路候选融合成前 `top_k` 条（纯函数，方便单测）。"""
    fused = reciprocal_rank_fusion(
        [
            [hit.chunk_id for hit in vector_hits],
            [hit.chunk_id for hit in lexical_hits],
        ],
        k=rrf_k,
    )
    vector_by_id = {hit.chunk_id: (rank, hit) for rank, hit in enumerate(vector_hits, start=1)}
    lexical_by_id = {hit.chunk_id: (rank, hit) for rank, hit in enumerate(lexical_hits, start=1)}

    merged: list[HybridHit] = []
    for chunk_id, rrf_score in fused.items():
        vector_entry = vector_by_id.get(chunk_id)
        lexical_entry = lexical_by_id.get(chunk_id)
        if vector_entry is not None:
            _, vector_base = vector_entry
            merged.append(
                HybridHit(
                    chunk_id=vector_base.chunk_id,
                    document_id=vector_base.document_id,
                    filename=vector_base.filename,
                    doc_type=vector_base.doc_type,
                    page=vector_base.page,
                    section=vector_base.section,
                    kind=vector_base.kind,
                    content=vector_base.content,
                    score=rrf_score,
                    distance=vector_base.distance,
                    vector_rank=vector_entry[0],
                    lexical_rank=lexical_entry[0] if lexical_entry is not None else None,
                    chunk_index=vector_base.chunk_index,
                )
            )
        elif lexical_entry is not None:
            _, lexical_base = lexical_entry
            merged.append(
                HybridHit(
                    chunk_id=lexical_base.chunk_id,
                    document_id=lexical_base.document_id,
                    filename=lexical_base.filename,
                    doc_type=lexical_base.doc_type,
                    page=lexical_base.page,
                    section=lexical_base.section,
                    kind=lexical_base.kind,
                    content=lexical_base.content,
                    score=rrf_score,
                    distance=None,
                    vector_rank=None,
                    lexical_rank=lexical_entry[0],
                    chunk_index=lexical_base.chunk_index,
                )
            )

    # 同分按 `chunk_id` 升序，保证结果确定性。
    merged.sort(key=lambda item: (-item.score, item.chunk_id))
    return merged[:top_k]


async def hybrid_search(
    session: AsyncSession,
    vector: Sequence[float],
    text: str,
    *,
    top_k: int = 5,
    mode: str = DEFAULT_MODE,
    rrf_k: int = DEFAULT_RRF_K,
    candidates: int | None = None,
    params: BM25Params | None = None,
    space: EmbeddingIdentity | None = None,
) -> list[HybridHit]:
    """三模式统一入口；向量通道要 `vector`，BM25 通道要原始文本 `text`。

    `top_k` 只决定返回几条，`candidates` 决定融合前每路召回几条（缺省 `candidate_pool(top_k)`）。
    """
    resolved = validate_mode(mode)
    if top_k <= 0:
        raise ValueError(f"top_k 必须是正数，收到 {top_k}")

    if resolved == "vector":
        hits = await search_chunks(session, vector, top_k=top_k, space=space)
        return [_from_search_hit(hit, rank) for rank, hit in enumerate(hits, start=1)]

    if resolved == "bm25":
        lexical_hits = await bm25_search(session, text, top_k=top_k, params=params)
        return [_from_lexical_hit(hit, rank) for rank, hit in enumerate(lexical_hits, start=1)]

    pool = candidate_pool(top_k) if candidates is None else candidates
    if pool <= 0:
        raise ValueError(f"candidates 必须是正数，收到 {pool}")
    vector_hits = await search_chunks(session, vector, top_k=pool, space=space)
    lexical_hits = await bm25_search(session, text, top_k=pool, params=params)
    return _fuse(vector_hits, lexical_hits, top_k=top_k, rrf_k=rrf_k)

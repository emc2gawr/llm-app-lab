"""W5-D2：混合检索 —— 向量召回 + BM25 召回，用 RRF 融合。

为什么需要"混合"：两路召回的失败模式恰好互补。

- **向量**（`embedding <=> :vector`）强在"换个说法"：问「注意力机制解决了什么」
  能命中讲 Transformer 的段落，哪怕一个字都不重合；弱在**专有名词、编号、
  罕见的机构名**——这些词在 embedding 空间里没有特殊位置，反而被"主题相近"
  的段落挤掉。
- **BM25** 反过来：词面命中就是词面命中，「MLF」「货币政策操作框架」这种词
  谁出现谁得分；但对"改写过的问法"完全无能为力（W4 现场数据里
  「注意力机制解决了什么问题」全落央行报告，就是这个病）。

融合为什么用 **RRF（Reciprocal Rank Fusion）** 而不是"加权分数和"：

1. 两路分数量纲完全不同 —— 余弦相似度在 `[-1, 1]`，BM25 是无上界的正数
   （实测 29.13、7.x 都有）。想加权就得先归一化，而归一化的方式（min-max /
   z-score / 除以最大值）每种都会引入一个"在这批数据上看起来合理"的假设，
   换一批文档就失效。
2. RRF 只用**排名**：`score(d) = Σ_i 1 / (k + rank_i(d))`，`k=60` 是原论文
   （Cormack et al., 2009）的经验值。排名对分数量纲不敏感，所以不用调权重。
3. 代价：丢掉了"两路分数各自有多确信"的信息 —— 一路以巨大优势排第一，和
   险胜排第一，在 RRF 里一样。这是有意换来的鲁棒性。

`mode` 三种取值（`GET /v1/search?mode=`）：

- `vector`：只走向量，行为和 W4 完全一致（`score = 1 - distance`）；
- `bm25`：只走 BM25（`score` 是 BM25 原始分，**只在本次查询内可比**）；
- `hybrid`：两路各召回 `candidate_pool(top_k)` 条，RRF 融合后取前 `top_k`。

注意 `score` 的含义**随模式变化**，响应里的 `mode` 字段必须一起看；跨模式比较
`score` 没有意义。这是 W5 决策里"不把不同模式的分数硬凑成一个口径"的直接后果。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from lab.rag.lexical import BM25Params, LexicalHit, bm25_search
from lab.rag.search import SearchHit, search_chunks

#: 三种检索模式。`Literal` 给 FastAPI 用，`RETRIEVAL_MODES` 给校验和文档用。
RetrievalMode = Literal["vector", "bm25", "hybrid"]

RETRIEVAL_MODES: Final[tuple[str, ...]] = ("vector", "bm25", "hybrid")

#: 默认模式：混合。W5 的交付物就是"默认就比纯向量好"，所以不把它做成 opt-in。
DEFAULT_MODE: Final[str] = "hybrid"

#: RRF 的平滑常数，来自原论文的经验值 60。
DEFAULT_RRF_K: Final[int] = 60

#: `matched_by` 的三种取值：这条命中的来源。
MATCHED_VECTOR: Final[str] = "vector"
MATCHED_LEXICAL: Final[str] = "bm25"
MATCHED_BOTH: Final[str] = "both"


@dataclass(frozen=True, slots=True)
class HybridHit:
    """一条融合后的命中。

    字段是 `SearchHit` 与 `LexicalHit` 的并集：`distance` 只有向量通道才有
    （纯 BM25 命中时是 `None`），`vector_rank` / `lexical_rank` 记录它在各路里
    的原始排名 —— 出问题时最想知道的就是"这条是向量捞的、还是关键词捞的、
    排第几"。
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
    """融合前每一路各召回多少条。

    `max(4 * top_k, 20)`：`top_k=5` 时每路 20 条 —— 只有候选比最终结果多得多，
    两路才有"交换名次"的空间；但也不能无限大，BM25 的候选是多词累加的
    SQL 结果，池子越大越慢。W6 会把系数当超参扫。
    """
    if top_k <= 0:
        raise ValueError(f"top_k 必须是正数，收到 {top_k}")
    return max(4 * top_k, 20)


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[int]],
    *,
    k: int = DEFAULT_RRF_K,
) -> dict[int, float]:
    """RRF：把若干"按名次排好的 id 列表"融合成 `id -> 分数`。

    公式 `score(d) = Σ_i 1 / (k + rank_i(d))`，`rank` 从 1 开始。

    `k` 越大，名次差异被压得越平（第 1 名和第 10 名差距变小），`k` 越小越
    偏向"某一路的头部"。60 是论文经验值，W6 会扫 `{20, 60, 100}`。

    同一个 id 在同一路里出现两次只算一次（正常不会发生，融合前顺手防了）。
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
                )
            )

    # 同分时按 `chunk_id` 升序，保证结果**确定性**（否则测试和调试页会随机抖动）。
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
) -> list[HybridHit]:
    """三模式统一入口：`vector` / `bm25` / `hybrid`。

    向量通道要调用方先把 `query` 向量化好（`vector`），BM25 通道要原始文本
    （`text`）—— 两条路输入不同，所以这里两个都收。

    `top_k` 只决定**返回几条**，`candidates` 决定**融合前每路召回几条**（缺省仍按
    `candidate_pool(top_k)`）；`params` 透传给 BM25 的 `k1` / `b`。W6 之前这两件事
    被 `candidate_pool` 绑死，"候选池多大才够"根本不是可调参数。
    """
    resolved = validate_mode(mode)
    if top_k <= 0:
        raise ValueError(f"top_k 必须是正数，收到 {top_k}")

    if resolved == "vector":
        hits = await search_chunks(session, vector, top_k=top_k)
        return [_from_search_hit(hit, rank) for rank, hit in enumerate(hits, start=1)]

    if resolved == "bm25":
        lexical_hits = await bm25_search(session, text, top_k=top_k, params=params)
        return [_from_lexical_hit(hit, rank) for rank, hit in enumerate(lexical_hits, start=1)]

    pool = candidate_pool(top_k) if candidates is None else candidates
    if pool <= 0:
        raise ValueError(f"candidates 必须是正数，收到 {pool}")
    vector_hits = await search_chunks(session, vector, top_k=pool)
    lexical_hits = await bm25_search(session, text, top_k=pool, params=params)
    return _fuse(vector_hits, lexical_hits, top_k=top_k, rrf_k=rrf_k)

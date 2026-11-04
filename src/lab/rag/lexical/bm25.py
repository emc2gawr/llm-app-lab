"""BM25：打分公式 + 基于 `chunk_terms` 的查询。

为什么自己算而不是让数据库算：Postgres 没有内置 BM25。`ts_rank` / `ts_rank_cd`
是"词频 + 覆盖密度"的启发式，没有 IDF 的文档频率项，也不是 BM25 的长度归一，
所以课程里"用 BM25 做关键词召回"这句话，靠 tsvector 只能算 BM25-like。

我们的做法：**分词和 tf 落库（`chunk_terms`），df/长度归一的打分发在应用层**。
代价是查询时多两次往返（语料统计 + 候选行），换来的是公式能讲清、参数能调、
换分词器只要换 `tokenize()`。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from lab.db.models import Chunk, ChunkTerm, Document
from lab.rag.lexical.tokenizer import tokenize
from lab.rag.lexical.types import LexicalHit

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

#: 经典默认值（Robertson & Zaragoza）。`k1` 控制词频饱和速度，`b` 控制长度惩罚强度。
DEFAULT_K1 = 1.2
DEFAULT_B = 0.75

#: 查询词条上限。bigram 会让一条 20 字的查询变成 ~19 个词条，200 字就是 ~199 个，
#: 这里截断是防守，正常中文问题用不到 64。
MAX_QUERY_TOKENS = 64


@dataclass(frozen=True, slots=True)
class BM25Params:
    """BM25 的两个可调参数，单独成类是为了能在脚本里扫参（k1 × b 网格）。"""

    k1: float = DEFAULT_K1
    b: float = DEFAULT_B

    def __post_init__(self) -> None:
        if self.k1 <= 0:
            raise ValueError(f"k1 必须为正数，收到 {self.k1}")
        if not 0.0 <= self.b <= 1.0:
            raise ValueError(f"b 必须在 [0, 1] 之间，收到 {self.b}")


def inverse_document_frequency(n_docs: int, df: int) -> float:
    """`ln(1 + (N - df + 0.5) / (df + 0.5))`。

    `+1` 不是装饰：经典 BM25 的 IDF 在 `df > N/2`（"的""是"这种词）时会变成负数，
    多词查询里负分会和正分互相抵消，出现"词越多分越低"的反直觉排序。
    这个变体保证 IDF 恒为正。
    """
    if n_docs <= 0 or df <= 0:
        return 0.0
    return math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))


def bm25_score(
    tf: int,
    dl: int,
    avgdl: float,
    idf_value: float,
    params: BM25Params | None = None,
) -> float:
    """单个文档对单个查询词的贡献分。

    - `tf` 是该词在文档里的出现次数；
    - `dl` 是文档长度（词条数），`avgdl` 是语料平均长度；
    - 分母里的 `k1 * (1 - b + b * dl / avgdl)` 就是长度归一：长文档要付"篇幅税"。

    `params` 用 None 而不是 `BM25Params()` 当默认值：可变/可构造的默认参数会被
    ruff 的 B008 拦下，而且默认值在函数定义时就固化了，改了类默认值不会生效。
    """
    if tf <= 0 or dl <= 0 or avgdl <= 0 or idf_value <= 0:
        return 0.0
    tuned = params or BM25Params()
    length_norm = 1.0 - tuned.b + tuned.b * dl / avgdl
    return idf_value * tf * (tuned.k1 + 1.0) / (tf + tuned.k1 * length_norm)


def _query_tokens(query: str) -> list[str]:
    """去重保序的查询词条（同一个词在一次查询里只算一遍 IDF，tf 由文档侧决定）。"""
    seen: set[str] = set()
    tokens: list[str] = []
    for token in tokenize(query):
        if token in seen:
            continue
        seen.add(token)
        tokens.append(token)
        if len(tokens) >= MAX_QUERY_TOKENS:
            break
    return tokens


async def _corpus_stats(session: AsyncSession) -> tuple[int, float]:
    """语料规模 `N` 与平均文档长度 `avgdl`（词条数口径，不是字符数）。"""
    document_count = await session.scalar(select(func.count()).select_from(Chunk))
    average_length = await session.scalar(select(func.coalesce(func.avg(Chunk.token_count), 0.0)))
    return int(document_count or 0), float(average_length or 0.0)


async def bm25_search(
    session: AsyncSession,
    query: str,
    *,
    top_k: int = 20,
    params: BM25Params | None = None,
) -> list[LexicalHit]:
    """按 BM25 打分返回 top_k 条切片。

    三次查询：语料统计 → 查询词的 df → 候选 (chunk, term, tf) + 长度。
    打分在 Python 里做，因为公式属于业务规则，放 SQL 里既难读也不好调参。
    """
    if top_k <= 0:
        raise ValueError(f"top_k 必须是正数，收到 {top_k}")

    tokens = _query_tokens(query)
    if not tokens:
        return []

    tuned = params or BM25Params()
    n_docs, average_length = await _corpus_stats(session)
    if n_docs == 0 or average_length <= 0:
        return []

    df_rows = await session.execute(
        select(ChunkTerm.term, func.count(ChunkTerm.chunk_id).label("df"))
        .where(ChunkTerm.term.in_(tokens))
        .group_by(ChunkTerm.term)
    )
    document_frequency: dict[str, int] = {term: int(df) for term, df in df_rows.all()}
    known_terms = [token for token in tokens if document_frequency.get(token, 0) > 0]
    if not known_terms:
        return []

    idf_by_term = {
        term: inverse_document_frequency(n_docs, document_frequency[term]) for term in known_terms
    }

    candidate_rows = await session.execute(
        select(ChunkTerm.chunk_id, ChunkTerm.term, ChunkTerm.tf).where(
            ChunkTerm.term.in_(known_terms)
        )
    )
    tf_by_chunk: dict[int, list[tuple[str, int]]] = {}
    for chunk_id, term, tf in candidate_rows.all():
        tf_by_chunk.setdefault(int(chunk_id), []).append((str(term), int(tf)))
    if not tf_by_chunk:
        return []

    length_rows = await session.execute(
        select(Chunk.id, Chunk.token_count).where(Chunk.id.in_(list(tf_by_chunk)))
    )
    length_by_chunk: dict[int, int] = {int(cid): int(dl) for cid, dl in length_rows.all()}

    scored: list[tuple[float, int]] = []
    for chunk_id, term_frequencies in tf_by_chunk.items():
        dl = length_by_chunk.get(chunk_id, 0)
        if dl <= 0:
            continue
        total = 0.0
        for term, tf in term_frequencies:
            idf_value = idf_by_term.get(term)
            if idf_value is None:
                continue
            total += bm25_score(tf, dl, average_length, idf_value, tuned)
        if total > 0:
            scored.append((total, chunk_id))

    if not scored:
        return []

    scored.sort(key=lambda item: (-item[0], item[1]))
    top = scored[:top_k]
    return await _load_hits(session, top)


async def _load_hits(
    session: AsyncSession, scored: Sequence[tuple[float, int]]
) -> list[LexicalHit]:
    """把 (score, chunk_id) 补成带溯源信息的命中，并保持打分顺序。"""
    ids = [chunk_id for _score, chunk_id in scored]
    rows = await session.execute(
        select(
            Chunk.id,
            Chunk.doc_id,
            Document.filename,
            Document.doc_type,
            Chunk.page,
            Chunk.section,
            Chunk.kind,
            Chunk.content,
        )
        .join(Document, Document.id == Chunk.doc_id)
        .where(Chunk.id.in_(ids))
    )
    by_id: dict[int, Any] = {int(row[0]): row for row in rows.all()}

    hits: list[LexicalHit] = []
    for rank, (score, chunk_id) in enumerate(scored, start=1):
        row = by_id.get(chunk_id)
        if row is None:
            continue
        hits.append(
            LexicalHit(
                chunk_id=int(row[0]),
                document_id=row[1],
                filename=str(row[2]),
                doc_type=str(row[3]),
                page=int(row[4]),
                section=row[5],
                kind=str(row[6]),
                content=str(row[7]),
                score=round(score, 6),
                rank=rank,
            )
        )
    return hits

"""把命中收拢到最相关的几篇文档：按分数选切片，再补相邻切片保持上下文。

问答的上下文质量取决于切片是否围绕同一段论述；命中散在多篇文档里时，模型容易在互不
相干的段落之间做错误拼接，或干脆按「资料不足」拒答。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from lab.rag.hybrid import HybridHit

#: 默认最多保留几篇文档、几段切片。
DEFAULT_FOCUS_DOCS: Final[int] = 2
DEFAULT_FOCUS_CHUNKS: Final[int] = 6


def focus_hits(
    hits: Sequence[HybridHit],
    *,
    max_docs: int = DEFAULT_FOCUS_DOCS,
    max_chunks: int = DEFAULT_FOCUS_CHUNKS,
) -> list[HybridHit]:
    """按文档聚拢命中：留分数最高的几篇，每篇先取最高分切片，再补它的前后邻居。

    `score` 只在同一次检索内可比（hybrid 是 RRF 分、vector 是相似度、bm25 是原始分），
    所以文档排序只用它，不跨模式换算。预算按文档平分，避免第一篇把额度吃光。
    """
    if max_docs <= 0 or max_chunks <= 0:
        raise ValueError(f"max_docs 与 max_chunks 必须是正数，收到 {max_docs} / {max_chunks}")
    if not hits:
        return []

    grouped: dict[str, list[HybridHit]] = {}
    for hit in hits:
        grouped.setdefault(str(hit.document_id), []).append(hit)

    ranked_docs = sorted(
        grouped.values(),
        key=lambda group: (max(hit.score for hit in group), str(group[0].document_id)),
        reverse=True,
    )

    selected: list[HybridHit] = []
    remaining = max_chunks
    docs = ranked_docs[:max_docs]
    for position, group in enumerate(docs):
        docs_left = len(docs) - position
        quota = max(1, remaining // docs_left)
        by_index: dict[int, HybridHit] = {}
        for hit in group:
            by_index.setdefault(hit.chunk_index, hit)
        ranked = sorted(group, key=lambda hit: (-hit.score, hit.chunk_index))

        # 按 chunk_id 去重：检索结果没填 chunk_index 时它们全是 0，按序号去重会误删。
        chosen: dict[int, HybridHit] = {}
        # 1) 先按分数取片段，留一半额度给相邻切片
        head_count = max(1, (quota + 1) // 2)
        for hit in ranked:
            if len(chosen) >= head_count:
                break
            chosen.setdefault(hit.chunk_id, hit)
        # 2) 给已选片段补前后邻居，相邻切片往往同一段推导
        for hit in ranked:
            if len(chosen) >= quota:
                break
            for neighbor_index in (hit.chunk_index + 1, hit.chunk_index - 1):
                if len(chosen) >= quota:
                    break
                neighbor = by_index.get(neighbor_index)
                if neighbor is not None:
                    chosen.setdefault(neighbor.chunk_id, neighbor)
        # 3) 还有额度就继续按分数补
        for hit in ranked:
            if len(chosen) >= quota:
                break
            chosen.setdefault(hit.chunk_id, hit)

        ordered = sorted(chosen.values(), key=lambda hit: (hit.chunk_index, hit.chunk_id))
        selected.extend(ordered)
        remaining -= len(ordered)
        if remaining <= 0:
            break
    return selected[:max_chunks]

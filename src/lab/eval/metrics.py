"""检索指标：Recall@k / Hit@k / MRR / nDCG；`no_answer` 题无 gold，不进任何分母。
Hit@k 命中任一 gold 即可，Recall@k 除以该题 gold 总数，nDCG 二值相关性、IDCG 取 min(gold 数, k)。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

#: 报告固定报这几个 k；10 是 `/v1/search` 的 `MAX_TOP_K`（20）的一半。
DEFAULT_KS = (1, 5, 10)


def hit_at_k(ranked: Sequence[int], gold: Sequence[int], *, k: int) -> bool:
    """top-k 里是否至少有一个 gold；无 gold（无答案题）返回 False。"""
    if k <= 0 or not gold:
        return False
    gold_set = set(gold)
    return any(chunk_id in gold_set for chunk_id in _distinct_first(ranked)[:k])


def _distinct_first(ranked: Sequence[int]) -> list[int]:
    """按首次出现顺序去重：RRF/分页拼接可能带重复 id，重复会占 top-k 名额并让 recall 超过 1。"""
    return list(dict.fromkeys(ranked))


def recall_at_k(ranked: Sequence[int], gold: Sequence[int], *, k: int) -> float:
    """top-k 命中的 gold 数 / 该题 gold 总数；无 gold 返回 0.0（调用方应跳过）。"""
    if k <= 0 or not gold:
        return 0.0
    gold_set = set(gold)
    found = sum(1 for chunk_id in _distinct_first(ranked)[:k] if chunk_id in gold_set)
    return found / len(gold_set)


def reciprocal_rank(ranked: Sequence[int], gold: Sequence[int]) -> float:
    """第一个 gold 的名次倒数（1/rank）；一个都没有返回 0.0。"""
    if not gold:
        return 0.0
    gold_set = set(gold)
    for rank, chunk_id in enumerate(ranked, start=1):
        if chunk_id in gold_set:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(ranked: Sequence[int], gold: Sequence[int], *, k: int) -> float:
    """二值相关性 nDCG@k：IDCG 按 min(gold 数, k) 个理想命中算，多 gold 题全中才得 1。"""
    if k <= 0 or not gold:
        return 0.0
    gold_set = set(gold)
    dcg = 0.0
    for position, chunk_id in enumerate(_distinct_first(ranked)[:k], start=1):
        if chunk_id in gold_set:
            dcg += 1.0 / math.log2(position + 1)
    ideal_hits = min(len(gold_set), k)
    idcg = sum(1.0 / math.log2(position + 1) for position in range(1, ideal_hits + 1))
    return dcg / idcg if idcg else 0.0


@dataclass(frozen=True, slots=True)
class Metrics:
    """某个 k 上的聚合指标；`n` 是参与计算的题数（已排除无 gold 题），不是总题数。"""

    k: int
    n: int
    hit: float
    recall: float
    mrr: float
    ndcg: float


def summarize(
    rankings: Sequence[tuple[tuple[int, ...], tuple[int, ...]]],
    *,
    ks: Sequence[int] = DEFAULT_KS,
) -> dict[int, Metrics]:
    """把 (排序结果, gold) 列表算成每个 k 上的指标；gold 为空的元组直接跳过，不进分母。"""
    usable = [(ranked, gold) for ranked, gold in rankings if gold]
    out: dict[int, Metrics] = {}
    for k in ks:
        if not usable:
            out[k] = Metrics(k=k, n=0, hit=0.0, recall=0.0, mrr=0.0, ndcg=0.0)
            continue
        count = len(usable)
        hits = sum(1 for ranked, gold in usable if hit_at_k(ranked, gold, k=k))
        recalls = sum(recall_at_k(ranked, gold, k=k) for ranked, gold in usable)
        rr = sum(reciprocal_rank(ranked, gold) for ranked, gold in usable)
        ndcg = sum(ndcg_at_k(ranked, gold, k=k) for ranked, gold in usable)
        out[k] = Metrics(
            k=k,
            n=count,
            hit=hits / count,
            recall=recalls / count,
            mrr=rr / count,
            ndcg=ndcg / count,
        )
    return out

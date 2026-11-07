"""检索指标：Recall@k / Hit@k / MRR / nDCG。

四个指标的分工（面试常问，写在这里省得每次重想）：

- **Hit@k**：top-k 里有没有**任意一个** gold。多跳题只命中一半也算 hit。
  它回答"用户能不能看到一个对的片段"。
- **Recall@k**：top-k 里命中的 gold 数 / 该题 gold 总数。多跳题的真正口径 ——
  只捞到一半证据，模型照样答不对。`no_answer` 题没有 gold，不进这个分母。
- **MRR**：第一个 gold 出现名次的倒数（没出现记 0）。它衡量"正确答案排得多靠前"，
  只看第一次命中，所以对"有一个对但排在 9 位"和"排在 1 位"区分明显。
- **nDCG@k**：带对数折扣的排序质量，多 gold 时比 MRR 合理。这里用二值相关性
  （是 gold 记 1，否则 0），IDCG 用 `min(gold 数, k)` 计算。

为什么 Hit@k 和 Recall@k 都要看：单 gold 题上两者恒等，多 gold 题上分叉。
30 条多跳题里 18 条有 2–3 个 gold，只报 Hit@5 会把它们算成"全中"。

为什么 MRR 和 nDCG 都要看：MRR 只看第一个命中，对"另一个 gold 从第 9 位
升到第 2 位"完全无感；nDCG 能感觉到。反过来 nDCG 对"第一个命中从第 1 位
掉到第 2 位"不敏感，MRR 会明显掉。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

#: 报告里固定报这几个 k。10 是 `/v1/search` 的 `MAX_TOP_K` 的一半，
#: 留一半空间观察"再放宽也救不回来"的情况。
DEFAULT_KS = (1, 5, 10)


def hit_at_k(ranked: Sequence[int], gold: Sequence[int], *, k: int) -> bool:
    """top-k 里是否至少有一个 gold。无 gold（无答案题）返回 False。"""
    if k <= 0 or not gold:
        return False
    gold_set = set(gold)
    return any(chunk_id in gold_set for chunk_id in _distinct_first(ranked)[:k])


def _distinct_first(ranked: Sequence[int]) -> list[int]:
    """按首次出现顺序去重。

    检索结果理论上不该有重复 chunk_id，但 RRF 融合、分页拼接、多路合并都可能
    引入重复。重复 id 在 top-k 窗口里会占掉名额，还会让 `recall_at_k` 算出
    1.5 这种大于 1 的数 —— 与其相信上游，不如在这里兜住。
    """
    return list(dict.fromkeys(ranked))


def recall_at_k(ranked: Sequence[int], gold: Sequence[int], *, k: int) -> float:
    """top-k 命中的 gold 占全部 gold 的比例。无 gold 返回 0.0（调用方应跳过）。"""
    if k <= 0 or not gold:
        return 0.0
    gold_set = set(gold)
    found = sum(1 for chunk_id in _distinct_first(ranked)[:k] if chunk_id in gold_set)
    return found / len(gold_set)


def reciprocal_rank(ranked: Sequence[int], gold: Sequence[int]) -> float:
    """第一个 gold 的名次倒数；一个都没有返回 0.0。"""
    if not gold:
        return 0.0
    gold_set = set(gold)
    for rank, chunk_id in enumerate(ranked, start=1):
        if chunk_id in gold_set:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(ranked: Sequence[int], gold: Sequence[int], *, k: int) -> float:
    """二值相关性 nDCG@k。

    IDCG 用 `min(len(gold), k)`：一题有 3 个 gold 但只看 top-5 时，
    理想排序是前 3 名全中，DCG 上限就是 1+1/log2(3)+1/log2(4)。
    """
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
    """一组题在某个 k 上的聚合指标。

    `n` 是参与计算的题数（已经排除了无答案题），不是总题数。
    """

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
    """把「(排序结果, gold)」列表算成每个 k 上的指标。

    无 gold 的题（`no_answer`）在调用方就被过滤掉了 —— 传进来会让
    Recall 分母变小、虚高。这里再兜一次：gold 为空的元组直接跳过。
    """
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

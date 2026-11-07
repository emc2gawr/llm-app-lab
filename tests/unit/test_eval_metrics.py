"""检索指标单测：先把数学钉死，再谈"检索效果好"。"""

from __future__ import annotations

import math

import pytest

from lab.eval.metrics import (
    Metrics,
    hit_at_k,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank,
    summarize,
)


class TestHitAtK:
    def test_hits_when_gold_in_window(self) -> None:
        assert hit_at_k([9, 8, 7], [8], k=2) is True

    def test_misses_when_gold_outside_window(self) -> None:
        assert hit_at_k([9, 8, 7], [8], k=1) is False

    def test_any_of_multiple_gold_counts(self) -> None:
        # 多跳题只捞到一个 gold 也算 hit —— 这是 Hit@k 和 Recall@k 分叉的根源。
        assert hit_at_k([5, 6, 7], [6, 99], k=2) is True

    def test_no_gold_is_never_a_hit(self) -> None:
        assert hit_at_k([1, 2, 3], [], k=10) is False

    @pytest.mark.parametrize("k", [0, -1])
    def test_non_positive_k_is_false(self, k: int) -> None:
        assert hit_at_k([1], [1], k=k) is False


class TestRecallAtK:
    def test_single_gold_found(self) -> None:
        assert recall_at_k([1, 2], [2], k=5) == pytest.approx(1.0)

    def test_single_gold_missing(self) -> None:
        assert recall_at_k([1, 2], [3], k=5) == pytest.approx(0.0)

    def test_partial_recall_on_multihop(self) -> None:
        # 3 个 gold 只捞到 1 个 → 1/3。这正是多跳题真正该看得数。
        assert recall_at_k([7, 8, 9], [8, 50, 51], k=5) == pytest.approx(1 / 3)

    def test_duplicate_hits_do_not_inflate(self) -> None:
        # 排序里出现重复 id（不该发生，但别让它把 recall 顶到 2.0）
        assert recall_at_k([7, 7, 7], [7, 8], k=5) == pytest.approx(0.5)

    def test_respects_k_window(self) -> None:
        assert recall_at_k([1, 2, 3], [3], k=2) == pytest.approx(0.0)
        assert recall_at_k([1, 2, 3], [3], k=3) == pytest.approx(1.0)


class TestReciprocalRank:
    def test_first_position(self) -> None:
        assert reciprocal_rank([5, 6], [5]) == pytest.approx(1.0)

    def test_third_position(self) -> None:
        assert reciprocal_rank([1, 2, 5], [5]) == pytest.approx(1 / 3)

    def test_missing_is_zero(self) -> None:
        assert reciprocal_rank([1, 2, 3], [99]) == pytest.approx(0.0)

    def test_uses_first_hit_only(self) -> None:
        # 两个 gold 分别在第 1 和第 2 名 → MRR 只看第一个，仍是 1.0
        assert reciprocal_rank([5, 6], [5, 6]) == pytest.approx(1.0)


class TestNdcg:
    def test_perfect_ranking(self) -> None:
        assert ndcg_at_k([5, 6], [5, 6], k=2) == pytest.approx(1.0)

    def test_single_gold_at_first(self) -> None:
        assert ndcg_at_k([5, 6, 7], [5], k=3) == pytest.approx(1.0)

    def test_single_gold_at_second(self) -> None:
        # 1/log2(3) 而不是 1 — 位置折扣生效
        assert ndcg_at_k([9, 5], [5], k=2) == pytest.approx(1.0 / math.log2(3))

    def test_ideal_dcg_capped_by_k(self) -> None:
        # 3 个 gold 但只看 top-2 → 理想情况是前 2 名全中，ndcg = 1.0
        assert ndcg_at_k([5, 6], [5, 6, 7], k=2) == pytest.approx(1.0)

    def test_no_gold_is_zero(self) -> None:
        assert ndcg_at_k([1, 2], [], k=5) == pytest.approx(0.0)


class TestSummarize:
    def test_averages_over_cases(self) -> None:
        rankings = [((1, 2, 3), (1,)), ((9, 8, 7), (7,))]
        result = summarize(rankings, ks=(1, 3))
        # Hit@1：第一条题第 1 名就中（1），第二条要第 3 名才中 → 0.5
        assert result[1].hit == pytest.approx(0.5)
        assert result[1].n == 2
        # Hit@3：两条都在 top-3 里 → 1.0
        assert result[3].hit == pytest.approx(1.0)

    def test_skips_cases_without_gold(self) -> None:
        # 无答案题传进来会把分母撑大、让指标虚高 —— 必须被跳过
        rankings = [((1, 2), (1,)), ((3, 4), ())]
        result = summarize(rankings, ks=(5,))
        assert result[5].n == 1
        assert result[5].recall == pytest.approx(1.0)

    def test_empty_input_gives_zero_metrics(self) -> None:
        result = summarize([], ks=(5,))
        assert result[5] == Metrics(k=5, n=0, hit=0.0, recall=0.0, mrr=0.0, ndcg=0.0)

    def test_default_ks_shape(self) -> None:
        result = summarize([((1,), (1,))])
        assert set(result) == {1, 5, 10}
        assert all(isinstance(value, Metrics) for value in result.values())

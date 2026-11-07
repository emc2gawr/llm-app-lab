"""`lab.eval.generation` 的单测：四个指标的口径。

重点覆盖两件事：
1. 分母。每个指标的分母都不一样，写错了数字就没法解释。
2. 有效拒答。`abstained OR uncited` 这个口径是 D2 实测发现的坑，
   只看 `abstained` 会把"模型自己说没有依据"算成错误。
"""

from __future__ import annotations

import pytest

from lab.eval.generation import (
    METRIC_NAMES,
    GenRecord,
    citation_hits,
    looks_abstained,
    summarize_generation,
)
from lab.eval.judge import CONFLICT, FAIL, PASS, UNKNOWN


def record(
    *,
    case_id: str = "f-001",
    case_type: str = "factual",
    abstained: bool = False,
    uncited: bool = False,
    cited_ids: tuple[int, ...] = (),
    invalid_citations: tuple[int, ...] = (),
    gold_ids: tuple[int, ...] = (1,),
    faithfulness: str = PASS,
    answer_relevance: str = PASS,
    cost_usd: float = 0.0,
) -> GenRecord:
    return GenRecord(
        case_id=case_id,
        case_type=case_type,
        answer="答案",
        abstained=abstained,
        uncited=uncited,
        cited_ids=cited_ids,
        invalid_citations=invalid_citations,
        gold_ids=gold_ids,
        faithfulness=faithfulness,
        answer_relevance=answer_relevance,
        cost_usd=cost_usd,
    )


def test_metric_names_are_the_four_required() -> None:
    assert METRIC_NAMES == (
        "faithfulness",
        "answer_relevance",
        "citation_hit",
        "abstain_accuracy",
    )


def test_effective_abstain_covers_uncited() -> None:
    """模型自己说没有依据（uncited）也算有效拒答 —— 这是 D2 踩出来的口径。"""
    assert record(uncited=True, gold_ids=()).effective_abstain
    assert record(abstained=True, gold_ids=()).effective_abstain
    assert not record(cited_ids=(1,)).effective_abstain


def test_should_abstain_only_for_no_gold() -> None:
    assert record(gold_ids=()).should_abstain
    assert not record(gold_ids=(1,)).should_abstain


def test_abstain_accuracy_denominator_is_all_cases() -> None:
    """分母是全部题，不是只有无答案题 —— 该答却拒了也要算错。"""
    records = [
        record(case_id="a", gold_ids=(), abstained=True),  # 该拒拒了 ✓
        record(case_id="b", gold_ids=(), uncited=True),  # 该拒拒了 ✓
        record(case_id="c", gold_ids=(), cited_ids=(5,)),  # 该拒没拒 ✗
        record(case_id="d", gold_ids=(1,), cited_ids=(1,)),  # 该答答了 ✓
        record(case_id="e", gold_ids=(1,), abstained=True),  # 该答却拒 ✗
    ]
    summary = summarize_generation(records)
    assert summary.total == 5
    assert summary.abstain_correct == 3
    assert summary.abstain_accuracy == pytest.approx(3 / 5)


def test_abstain_accuracy_empty_is_zero() -> None:
    assert summarize_generation([]).abstain_accuracy == 0.0


def test_faithfulness_skips_unknown_and_conflict() -> None:
    """判官没给出确定结论的题不进分母。"""
    records = [
        record(case_id="a", faithfulness=PASS),
        record(case_id="b", faithfulness=FAIL),
        record(case_id="c", faithfulness=UNKNOWN),
        record(case_id="d", faithfulness=CONFLICT),
    ]
    summary = summarize_generation(records)
    assert summary.faithfulness_graded == 2
    assert summary.faithfulness_pass == 1
    assert summary.faithfulness_rate == pytest.approx(0.5)
    assert summary.unknown == 1
    assert summary.conflicts == 1


def test_relevance_rate_independent_of_faithfulness() -> None:
    records = [
        record(case_id="a", faithfulness=PASS, answer_relevance=FAIL),
        record(case_id="b", faithfulness=FAIL, answer_relevance=PASS),
    ]
    summary = summarize_generation(records)
    assert summary.faithfulness_rate == pytest.approx(0.5)
    assert summary.relevance_rate == pytest.approx(0.5)


def test_rate_is_zero_when_nothing_graded() -> None:
    summary = summarize_generation([record(faithfulness=UNKNOWN, answer_relevance=UNKNOWN)])
    assert summary.faithfulness_rate == 0.0
    assert summary.relevance_rate == 0.0


def test_conflict_counted_when_either_metric_conflicts() -> None:
    records = [
        record(case_id="a", faithfulness=CONFLICT, answer_relevance=PASS),
        record(case_id="b", faithfulness=PASS, answer_relevance=CONFLICT),
    ]
    assert summarize_generation(records).conflicts == 2


def test_citation_hit_requires_citation_and_gold() -> None:
    assert citation_hits(record(cited_ids=(1,), gold_ids=(1,))) is True
    assert citation_hits(record(cited_ids=(9,), gold_ids=(1,))) is False


def test_citation_hit_none_cases() -> None:
    """拒答 / 没引用 / 无 gold 都返回 None，不污染分母。"""
    assert citation_hits(record(abstained=True, cited_ids=(1,))) is None
    assert citation_hits(record(cited_ids=())) is None
    assert citation_hits(record(gold_ids=(), cited_ids=(1,))) is None


def test_citation_hit_partial_overlap_counts_as_hit() -> None:
    """引用了 3 条，其中 1 条是 gold 就算命中。"""
    assert citation_hits(record(cited_ids=(7, 1, 8), gold_ids=(1, 2))) is True


def test_citation_hit_rate_denominator() -> None:
    records = [
        record(case_id="a", cited_ids=(1,), gold_ids=(1,)),  # 命中
        record(case_id="b", cited_ids=(9,), gold_ids=(1,)),  # 没命中
        record(case_id="c", abstained=True),  # 不进分母
        record(case_id="d", cited_ids=()),  # 不进分母
    ]
    summary = summarize_generation(records)
    assert summary.citation_checked == 2
    assert summary.citation_hit == 1
    assert summary.citation_hit_rate == pytest.approx(0.5)


def test_citation_valid_rate() -> None:
    """有效引用率分母 = 给了 [n] 标记的题，分子 = 其中没有越界编号的题。"""
    records = [
        record(case_id="a", cited_ids=(1,)),  # 有标记，无越界 → 有效
        record(case_id="b", uncited=True),  # 一个 [n] 都没给，不进分母
        record(case_id="c", cited_ids=(1,), invalid_citations=(99,)),  # 越界 → 无效
        record(case_id="d", abstained=True),  # 进分母
    ]
    summary = summarize_generation(records)
    # a 和 c 都给了 [n] 标记 → 分母 2；c 里出现了 [99]（资料只有 5 条）→ 只有 a 算有效
    assert summary.citation_marked == 2
    assert summary.citation_valid == 1
    assert summary.citation_valid_rate == pytest.approx(0.5)


def test_citation_valid_rate_counts_all_invalid_too() -> None:
    """只给了越界编号的答案也要进分母，否则"全都在乱指"会算成满分。"""
    records = [record(case_id="a", invalid_citations=(99,))]
    summary = summarize_generation(records)
    assert summary.citation_marked == 1
    assert summary.citation_valid == 0
    assert summary.citation_valid_rate == pytest.approx(0.0)


def test_cost_is_summed() -> None:
    records = [record(cost_usd=0.01), record(cost_usd=0.02)]
    assert summarize_generation(records).cost_usd == pytest.approx(0.03)


def test_answerable_and_no_answer_counts() -> None:
    records = [
        record(case_id="a", gold_ids=(1,)),
        record(case_id="b", gold_ids=(1, 2)),
        record(case_id="c", gold_ids=()),
    ]
    summary = summarize_generation(records)
    assert summary.answerable == 2
    assert summary.no_answer == 1


def test_looks_abstained_detects_marker() -> None:
    """模型自陈没有依据的固定话术要能识别出来。"""
    assert looks_abstained("知识库里没有找到足够依据来回答这个问题。")
    assert looks_abstained("知识库里没有找到足够依据。资料仅显示美联储维持利率不变 [4]。")


def test_looks_abstained_negative() -> None:
    """正常作答的正文不能被误判。"""
    assert not looks_abstained("2024年上半年GDP同比增长5.0% [1]。")
    assert not looks_abstained("")


def test_effective_abstain_includes_says_no_evidence() -> None:
    """第三种拒答信号：正文自陈无依据，但仍然带了引用。"""
    record = GenRecord(
        case_id="n-008",
        case_type="no_answer",
        answer="知识库里没有找到足够依据。资料仅含历史数据 [1][2]。",
        abstained=False,
        uncited=False,
        says_no_evidence=True,
        cited_ids=(1, 2),
        gold_ids=(),
    )
    assert record.effective_abstain
    assert record.should_abstain


def test_says_no_evidence_improves_abstain_accuracy() -> None:
    """把自陈无依据算成有效拒答后，拒答准确率应该上升而不是持平。"""
    without = summarize_generation(
        [
            GenRecord(
                case_id="n-1",
                case_type="no_answer",
                answer="知识库里没有找到足够依据。资料仅含历史数据 [1]。",
                abstained=False,
                uncited=False,
                cited_ids=(1,),
                gold_ids=(),
            )
        ]
    )
    with_flag = summarize_generation(
        [
            GenRecord(
                case_id="n-1",
                case_type="no_answer",
                answer="知识库里没有找到足够依据。资料仅含历史数据 [1]。",
                abstained=False,
                uncited=False,
                says_no_evidence=True,
                cited_ids=(1,),
                gold_ids=(),
            )
        ]
    )
    assert without.abstain_accuracy == 0.0
    assert with_flag.abstain_accuracy == 1.0


def test_relevance_skipped_is_not_counted_as_unknown() -> None:
    """无答案题的 relevance 是"按设计不判"，不能混进 unknown。

    unknown 的含义是"尺子坏了"，skipped 的含义是"这把尺子不适用于这类题"。
    混在一起的后果是：25 条无答案题把 unknown 灌满，看不出判官到底可不可信。
    """
    summary = summarize_generation(
        [
            GenRecord(
                case_id="n-1",
                case_type="no_answer",
                answer="知识库里没有找到足够依据。",
                abstained=True,
                uncited=True,
                faithfulness=UNKNOWN,
                answer_relevance=UNKNOWN,
                gold_ids=(),
            ),
            GenRecord(
                case_id="f-1",
                case_type="factual",
                answer="答案是 5% [1]。",
                abstained=False,
                uncited=False,
                faithfulness=PASS,
                answer_relevance=PASS,
                cited_ids=(1,),
                gold_ids=(1,),
            ),
        ]
    )
    assert summary.relevance_skipped == 1
    assert summary.unknown == 0


def test_real_judge_failure_still_counts_as_unknown() -> None:
    """可答题上判官输出不合规，仍然要算 unknown。"""
    summary = summarize_generation(
        [
            GenRecord(
                case_id="f-1",
                case_type="factual",
                answer="答案是 5% [1]。",
                abstained=False,
                uncited=False,
                faithfulness=UNKNOWN,
                answer_relevance=PASS,
                cited_ids=(1,),
                gold_ids=(1,),
            ),
        ]
    )
    assert summary.unknown == 1
    assert summary.relevance_skipped == 0


def test_says_no_evidence_is_not_graded_and_not_unknown() -> None:
    """自陈「没有依据」的答案按设计不送判官：既不算进分母，也不算 unknown。

    实测 6 条判 fail 的答案全属此类 —— 判官把「资料未给出 X」这种否定陈述
    判成了编造。让它留在分母里等于用一把已知有偏的尺子量最可疑的样本。
    """
    summary = summarize_generation(
        [
            GenRecord(
                case_id="f-9",
                case_type="factual",
                answer="知识库里没有找到足够依据。资料中未提及该论文。",
                abstained=False,
                uncited=False,
                says_no_evidence=True,
                faithfulness=UNKNOWN,
                answer_relevance=UNKNOWN,
                gold_ids=(1,),
            ),
        ]
    )
    assert summary.refusal_skipped == 1
    assert summary.faithfulness_graded == 0
    assert summary.relevance_graded == 0
    assert summary.unknown == 0


def test_refusal_skipped_excludes_backend_abstain() -> None:
    """后端阈值拒答不算 refusal_skipped —— 那两种是完全不同的信号，别混。"""
    summary = summarize_generation(
        [
            GenRecord(
                case_id="n-9",
                case_type="no_answer",
                answer="知识库里没有找到足够依据。",
                abstained=True,
                uncited=True,
                says_no_evidence=True,
                gold_ids=(),
            ),
        ]
    )
    assert summary.refusal_skipped == 0
    assert summary.abstain_skipped == 1
    assert summary.unknown == 0


def test_backend_abstain_still_graded_when_no_flag() -> None:
    """没有自陈标志的作答仍然照常进判官分母（护栏：别把正常答案也漏掉）。"""
    summary = summarize_generation(
        [
            GenRecord(
                case_id="f-8",
                case_type="factual",
                answer="2024 年上半年 GDP 同比增长 5.0% [1]。",
                abstained=False,
                uncited=False,
                says_no_evidence=False,
                faithfulness=PASS,
                answer_relevance=PASS,
                cited_ids=(1,),
                gold_ids=(1,),
            ),
        ]
    )
    assert summary.refusal_skipped == 0
    assert summary.faithfulness_graded == 1
    assert summary.faithfulness_rate == 1.0


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))

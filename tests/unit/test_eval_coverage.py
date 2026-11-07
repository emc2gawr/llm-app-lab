"""`lab.eval.coverage` 的单元测试。

重点不是覆盖率算术本身（那很简单），而是三件事：
1. 切片边界一动，同一个句子被拆到两片里时，**拼起来要算覆盖**（这是换 chunk_size
   之后唯一公平的口径）；
2. 表格分隔行 `| --- |` 不能白送覆盖率；
3. 太短的片段不进分母（它会在任何正文里撞上）。
"""

from __future__ import annotations

from lab.eval.coverage import (
    MIN_UNIT_CHARS,
    coverage_ratio,
    normalize,
    split_units,
    summarize_content,
)


def test_normalize_strips_all_whitespace() -> None:
    assert normalize("公开市场 操作\n净投放\t1000 亿元") == "公开市场操作净投放1000亿元"


def test_split_units_keeps_sentences_and_drops_short_pieces() -> None:
    text = "公开市场操作净投放1000亿元。逆回购余额回落至8000亿元。短句。"
    units = split_units(text)
    assert "公开市场操作净投放1000亿元" in units
    assert "逆回购余额回落至8000亿元" in units
    # "短句" 只有 2 个字，低于 MIN_UNIT_CHARS，不该进分母
    assert "短句" not in units
    assert all(len(unit) >= MIN_UNIT_CHARS for unit in units)
    # 断言保留顺序：正文靠前的片段先出现
    assert units.index("公开市场操作净投放1000亿元") < units.index("逆回购余额回落至8000亿元")


def test_split_units_drops_table_separator_rows() -> None:
    text = (
        "| Capability | FDO | aFDO |\n| --- | --- | --- |\n| Persistent identification | 是 | 否 |"
    )
    units = split_units(text)
    assert not any(set(unit) <= set("|-:") for unit in units)
    assert any("Persistentidentification" in unit for unit in units)


def test_split_units_dedupes_in_order() -> None:
    text = "公开市场操作净投放1000亿元。公开市场操作净投放1000亿元。"
    units = split_units(text)
    assert len(units) == 1


def test_coverage_counts_sentence_split_across_two_chunks() -> None:
    # 一句完整的话被切成两半，两片都召回时应该算完整覆盖
    gold = "上半年企业累计签发商业汇票9.3万亿元"
    assert coverage_ratio(gold, ["上半年企业累计签发商业汇票", "9.3万亿元"]) == 1.0


def test_coverage_is_partial_when_only_half_retrieved() -> None:
    gold = "公开市场操作净投放1000亿元。逆回购余额回落至8000亿元。"
    ratio = coverage_ratio(gold, ["公开市场操作净投放1000亿元"])
    assert ratio == 0.5


def test_coverage_zero_when_nothing_retrieved() -> None:
    assert coverage_ratio("公开市场操作净投放1000亿元", []) == 0.0


def test_coverage_zero_for_empty_gold() -> None:
    assert coverage_ratio("   \n  ", ["任何内容任何内容任何内容"]) == 0.0


def test_tiny_gold_text_yields_zero_not_one() -> None:
    # 全是分隔符的 gold（理论上不该出现，但数据脏的时候要安全退化成 0，不是 1）
    assert coverage_ratio("| --- | --- |", ["随便什么内容随便什么内容"]) == 0.0


def test_short_gold_text_below_floor_is_not_auto_covered() -> None:
    short = "a" * (MIN_UNIT_CHARS - 1)
    assert split_units(short) == ()
    assert coverage_ratio(short, [short]) == 0.0


def test_summarize_content_reports_hit_and_recall() -> None:
    gold = "公开市场操作净投放1000亿元。逆回购余额回落至8000亿元。"
    pairs = [
        (gold, ["公开市场操作净投放1000亿元", "逆回购余额回落至8000亿元"]),
        (gold, ["完全不相干的一段正文内容啊"]),
    ]
    stats = summarize_content(pairs, ks=(1, 2), hit_floor=0.5)
    # k=1 时第 1 题只覆盖一半（0.5，刚好达到 floor）
    assert stats[1].n == 2
    assert stats[1].recall == 0.25  # (0.5 + 0) / 2
    assert stats[1].hit == 0.5  # 第 1 题 0.5 >= 0.5 记 hit
    assert stats[2].recall == 0.5  # (1.0 + 0) / 2
    assert stats[2].hit == 0.5


def test_summarize_content_skips_cases_without_gold() -> None:
    stats = summarize_content([("", ["随便什么内容随便什么内容"])], ks=(5,))
    assert stats[5].n == 0
    assert stats[5].recall == 0.0

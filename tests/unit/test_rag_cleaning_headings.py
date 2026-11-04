"""W4-D3：标题层级推断（只给"解析器没给层级"的块兜底）。"""

from __future__ import annotations

import pytest

from lab.rag.cleaning.headings import infer_heading_level


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("第一章 总则", 1),
        ("第 3 章 检索", 1),
        ("1 总体情况", 1),
        ("1.2 向量索引", 2),
        ("3.4.1 参数选择", 3),
        ("一、总体情况", 2),
        ("（一）总体情况", 3),
        ("(1) 采样策略", 3),
        ("附录A 术语表", 1),
    ],
)
def test_recognisable_heading_shapes(text: str, expected: int) -> None:
    assert infer_heading_level(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "2026 年 5 月",
        "1706.03762 Attention Is All You Need",
        "1.5 亿元用于补充资本",
        "这是一句正文，包含逗号。",
        "",
        "   ",
    ],
)
def test_sentences_and_numbers_are_not_headings(text: str) -> None:
    # 四条反例各自对应一个真实误判风险：日期、arXiv 编号、金额、普通句子。
    assert infer_heading_level(text) == 0


def test_too_long_text_is_not_a_heading() -> None:
    assert infer_heading_level("第 1 章 " + "字" * 80) == 0


def test_heading_with_trailing_period_is_a_sentence() -> None:
    assert infer_heading_level("1. 总则。") == 0

"""token 估算的单元测试。

估算器是切片预算的尺子，尺子歪了所有断言都会歪，所以这里把规则一条条钉死：
CJK 1 字 1 token、英文 4 字符 1 token（向上取整）、数字 3 字符 1 token、
ASCII 标点与空白不计。**这里不追求"和真 tokenizer 一模一样"**，只追求
"规则稳定、可解释、可替换"。
"""

from __future__ import annotations

from lab.rag.chunking.tokens import estimate_tokens, heuristic_counter


def test_empty_text_is_zero_tokens() -> None:
    assert estimate_tokens("") == 0


def test_cjk_counts_one_token_per_char() -> None:
    # 中文：一个汉字 1 token，"货币政策" 就是 4
    assert estimate_tokens("货币政策") == 4


def test_cjk_punctuation_is_not_counted() -> None:
    # 中文标点走"其它"分支不计 token；这也解释了估算的 ±15% 误差来源
    assert estimate_tokens("政策，执行。") == 4


def test_latin_word_is_four_chars_per_token() -> None:
    # "monetary" 8 字符 → 2 token
    assert estimate_tokens("monetary") == 2


def test_latin_short_word_rounds_up_to_one() -> None:
    # 一个 3 字符的词不能被算成 0（否则长文本会被严重低估）
    assert estimate_tokens("rag") == 1


def test_digits_are_three_chars_per_token() -> None:
    # 9 位数字 → 3 token
    assert estimate_tokens("202610311") == 3


def test_whitespace_and_ascii_punctuation_cost_nothing() -> None:
    # "hello" 和 "world" 各 5 字符 → 各 2 token（向上取整），逗号空格不计
    assert estimate_tokens("hello, world!") == 4


def test_mixed_text_adds_up() -> None:
    # "GDP" → 1 token；"增长" → 2；"5" 与 "2" 各 1（小数点把它们断成两个数字串）
    assert estimate_tokens("GDP增长5.2") == 5


def test_heuristic_counter_is_the_default_callable() -> None:
    assert heuristic_counter("货币政策") == estimate_tokens("货币政策")

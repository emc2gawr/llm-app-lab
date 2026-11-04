"""W4-D3：合并硬换行与压空白（纯函数，不解析文件、不连库、不花钱）。"""

from __future__ import annotations

from lab.rag.cleaning.text import (
    clean_paragraph,
    merge_hard_wraps,
    normalize_spaces,
    strip_control_chars,
)


def test_cjk_lines_are_joined_without_space() -> None:
    # PDF 里一段中文会被抽成好几行，直接按行切片会把一句话切成三片。
    text, joins = merge_hard_wraps("企业知识库的检索\n效果取决于数据质量")
    assert text == "企业知识库的检索效果取决于数据质量"
    assert joins == 1


def test_ascii_lines_are_joined_with_one_space() -> None:
    text, _ = merge_hard_wraps("retrieval augmented\n generation")
    assert text == "retrieval augmented generation"


def test_hyphenated_word_is_rejoined() -> None:
    # 英文排版会把词断开：`vec-` + `tor`，连字符要丢掉而不是留着。
    text, _ = merge_hard_wraps("vec-\ntor")
    assert text == "vector"


def test_no_space_before_closing_punctuation() -> None:
    text, _ = merge_hard_wraps("第一行\n，第二行")
    assert text == "第一行，第二行"


def test_paragraph_breaks_are_preserved() -> None:
    # 空行是段落边界，D4 做语义切片要用它，所以不能被合并吃掉。
    text, joins = merge_hard_wraps("第一段\n\n第二段")
    assert text == "第一段\n\n第二段"
    assert joins == 0


def test_soft_hyphen_is_removed() -> None:
    # 软连字符不可见，但会进 token 统计、也会进向量。
    text, _ = merge_hard_wraps("co\u00adoperate")
    assert text == "cooperate"


def test_digit_and_unit_are_joined_without_space() -> None:
    # `2026` + `年` 在中文里是连着写的，不该补空格。
    text, _ = merge_hard_wraps("2026\n年5 月")
    assert text == "2026年5 月"


def test_normalize_spaces_collapses_runs_and_trims() -> None:
    assert normalize_spaces("  a   b\u3000c  ") == "a b c"


def test_clean_paragraph_combines_both_steps() -> None:
    text, joins = clean_paragraph("  检索\n效果  ")
    assert text == "检索效果"
    assert joins == 1


def test_strip_control_chars_removes_nul_and_friends() -> None:
    # PDF 子集字体漏出来的编码残留：肉眼不可见，但 PostgreSQL 的 text 列拒收。
    dirty = "正常文本" + chr(0) + "带 NUL" + chr(1) + chr(0x13) + chr(0x17) + "结尾"
    assert strip_control_chars(dirty) == "正常文本带 NUL结尾"


def test_strip_control_chars_keeps_newline_and_tab() -> None:
    # 换行是段落边界、制表符是表格分隔符，都不能删。
    text = "第一行\n第二行\t单元格"
    assert strip_control_chars(text) == text


def test_strip_control_chars_drops_carriage_return() -> None:
    # CRLF 统一成 LF：留着回车会让切片文本里混进看不见的字符。
    assert strip_control_chars("a\r\nb\r") == "a\nb"

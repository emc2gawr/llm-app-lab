"""段落 / 句子 / 硬切 的单元测试。

这三层是切片器的地基：段落决定"哪里是语义边界"，句子决定"从哪里可以断"，
硬切是"实在没办法时"的兜底。每一层的边界条件都在这里钉住，切片器本身才敢写短。
"""

from __future__ import annotations

import pytest

from lab.rag.chunking.split import hard_split, split_paragraphs, split_sentences


def test_split_paragraphs_on_blank_lines() -> None:
    text = "第一段第一句。\n第一段第二句。\n\n第二段。"
    assert split_paragraphs(text) == ["第一段第一句。\n第一段第二句。", "第二段。"]


def test_split_paragraphs_falls_back_to_lines_without_blank_line() -> None:
    # 清洗层对"没有空行"的文本不做假设，这里必须兜底，否则整篇会被当一个段落
    text = "第一行。\n第二行。\n第三行。"
    assert split_paragraphs(text) == ["第一行。", "第二行。", "第三行。"]


def test_split_paragraphs_drops_empty_blocks() -> None:
    assert split_paragraphs("\n\n\n") == []


def test_split_sentences_breaks_on_cjk_terminators() -> None:
    text = "第一句。第二句！第三句？第四句；"
    assert split_sentences(text) == ["第一句。", "第二句！", "第三句？", "第四句；"]


def test_split_sentences_keeps_closing_quote_with_sentence() -> None:
    # 引号被切到下一句开头，切片就会以一个孤零零的 "”" 开头 —— 这是要避免的
    text = "他说“要稳健”。下一句。"
    assert split_sentences(text) == ["他说“要稳健”。", "下一句。"]


def test_split_sentences_keeps_tail_without_terminator() -> None:
    assert split_sentences("没有句号的尾巴") == ["没有句号的尾巴"]


def test_split_sentences_handles_ascii_punctuation() -> None:
    assert split_sentences("First one. Second one?") == ["First one.", "Second one?"]


def test_hard_split_respects_limit() -> None:
    text = "abcdefghij" * 5  # 50 字符
    pieces = hard_split(text, limit=12, counter=len)
    assert "".join(pieces) == text
    assert all(len(piece) <= 12 for piece in pieces)
    assert len(pieces) == 5  # 50 / 12 向上取整


def test_hard_split_returns_empty_for_blank_text() -> None:
    assert hard_split("   \n  ", limit=10, counter=len) == []


def test_hard_split_rejects_non_positive_limit() -> None:
    with pytest.raises(ValueError, match="limit"):
        hard_split("abc", limit=0, counter=len)


def test_hard_split_uses_counter_not_length() -> None:
    # 计数器是"每个字符算 2 token"，所以 limit=10 只能容纳 5 个字符
    pieces = hard_split("abcdefghij", limit=10, counter=lambda text: len(text) * 2)
    assert len(pieces) == 2
    assert all(len(piece) <= 5 for piece in pieces)

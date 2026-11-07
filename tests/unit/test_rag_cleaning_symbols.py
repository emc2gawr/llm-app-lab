"""D5 fix 1 的单测：私用区符号归一。

覆盖四件事：
1. 有证据的两个码点换成可读符号（F050→✓、F04F→✗）。
2. 没证据的私用区字符删除（p14 的 Wingdings 装饰符）。
3. 无 PUA 时原样返回（快路径不能改动文本）。
4. 接进清洗主流程后：表格块的勾叉变成可读字符，`CleanStats.symbols_normalized` 计数正确。

第 4 条是这个 fix 的终点 —— 前三条只证明工具函数对，不证明它真的被用上了。
"""

from __future__ import annotations

from collections.abc import Sequence

from lab.rag.cleaning import clean_document
from lab.rag.cleaning.symbols import count_private_use, has_private_use, normalize_symbols
from lab.rag.types import BBox, BlockKind, ParsedDocument, ParsedPage, TextBlock

BODY_BBOX: BBox = (72.0, 300.0, 523.0, 500.0)


def test_maps_check_and_cross() -> None:
    assert normalize_symbols("\uf050") == "✓"
    assert normalize_symbols("\uf04f") == "✗"


def test_drops_unmapped_private_use() -> None:
    """p14 的 Wingdings 装饰符没有语义证据，删掉而不是猜。"""
    assert normalize_symbols("a\uf08cb") == "ab"
    assert normalize_symbols("\uf08d Benign != Pathogenic") == " Benign != Pathogenic"


def test_keeps_text_without_private_use() -> None:
    text = "2024年上半年GDP同比增长5.0% [1]。"
    assert normalize_symbols(text) == text


def test_mixed_private_use_in_one_string() -> None:
    # U+E123 落在私用区（E000–F8FF）内但没有映射 → 删掉
    assert normalize_symbols("a\uf050b\ue123c") == "a✓bc"


def test_has_private_use_and_count() -> None:
    assert has_private_use("\uf050")
    assert not has_private_use("正常文本")
    assert count_private_use("\uf050\uf04f\ue123") == 3


def _block(text: str, *, number: int = 0, kind: BlockKind = "text") -> TextBlock:
    return TextBlock(text=text, bbox=BODY_BBOX, block_number=number, block_kind=kind)


def _page(number: int, blocks: Sequence[TextBlock]) -> ParsedPage:
    return ParsedPage(page_number=number, width=720.0, height=540.0, blocks=tuple(blocks))


def _document(*pages: ParsedPage) -> ParsedDocument:
    return ParsedDocument(source_name="demo.pptx", doc_type="pptx", pages=tuple(pages))


def test_table_symbols_become_readable_markdown() -> None:
    """端到端：PPT 表格里的 Wingdings 勾叉经过清洗后是 ✓/✗，不再是私用区码点。"""
    tsv = "Capability\tFDO\taFDO\nDeclared operations\t\uf04f\t\uf050"
    result = clean_document(_document(_page(1, [_block(tsv, number=0, kind="table")])))

    markdown = result.document.pages[0].blocks[0].text
    assert "\uf04f" not in markdown
    assert "\uf050" not in markdown
    assert "| Declared operations | ✗ | ✓ |" in markdown
    assert result.stats.tables_converted == 1
    assert result.stats.symbols_normalized == 2


def test_text_block_symbols_are_normalized_too() -> None:
    """p14 是正文 text 块 —— 归一不能只挂在表格分支上。"""
    result = clean_document(_document(_page(1, [_block("状态\uf050 完成", number=0)])))

    assert result.document.pages[0].blocks[0].text == "状态✓ 完成"
    assert result.stats.symbols_normalized == 1


def test_symbols_normalized_is_zero_for_clean_text() -> None:
    result = clean_document(_document(_page(1, [_block("普通正文", number=0)])))

    assert result.stats.symbols_normalized == 0

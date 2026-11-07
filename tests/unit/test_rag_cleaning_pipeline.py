"""W4-D3：清洗主流程（四步串联 + 数字口径）。"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from lab.rag.cleaning import clean_document
from lab.rag.errors import EmptyTextLayerError
from lab.rag.types import BBox, BlockKind, ParsedDocument, ParsedPage, TextBlock

HEADER_BBOX: BBox = (72.0, 10.0, 523.0, 30.0)
FOOTER_BBOX: BBox = (72.0, 800.0, 523.0, 830.0)
BODY_BBOX: BBox = (72.0, 300.0, 523.0, 500.0)


def _block(
    text: str,
    *,
    number: int,
    bbox: BBox = BODY_BBOX,
    kind: BlockKind = "text",
    heading_level: int = 0,
) -> TextBlock:
    return TextBlock(
        text=text,
        bbox=bbox,
        block_number=number,
        heading_level=heading_level,
        block_kind=kind,
    )


def _page(number: int, blocks: Sequence[TextBlock], *, height: float = 842.0) -> ParsedPage:
    return ParsedPage(page_number=number, width=595.0, height=height, blocks=tuple(blocks))


def _document(*pages: ParsedPage) -> ParsedDocument:
    return ParsedDocument(source_name="probe.pdf", doc_type="pdf", pages=tuple(pages))


def test_pipeline_cleans_all_four_things() -> None:
    pages = (
        _page(
            1,
            [
                _block("报告 2026 内部资料", number=0, bbox=HEADER_BBOX),
                _block("企业知识库的检索\n效果取决于数据质量", number=1),
                _block("指标\t值\n缺口\t1200", number=2, kind="table"),
            ],
        ),
        _page(
            2,
            [
                _block("报告 2026 内部资料", number=0, bbox=HEADER_BBOX),
                _block("第 2 章 检索", number=1),
                _block("向量\n索引", number=2),
            ],
        ),
    )
    result = clean_document(_document(*pages))

    assert result.stats.dropped_blocks == 2
    assert result.stats.merged_lines == 2
    assert result.stats.tables_converted == 1
    assert result.stats.headings_inferred == 1
    assert result.stats.chars_after < result.stats.chars_before
    assert "| 指标 | 值 |" in result.document.text
    assert "企业知识库的检索效果取决于数据质量" in result.document.text
    # 解析器没给层级，靠"第 2 章"的形态推断出 1 级标题。
    assert result.document.pages[1].blocks[0].heading_level == 1


def test_document_with_only_headers_raises_empty_text_layer() -> None:
    # 清完只剩空白时必须炸：否则 D4 会切出 0 个切片、D5 静默入库 0 行，
    # 表现成"检索不到"，查起来极贵。
    with pytest.raises(EmptyTextLayerError) as exc_info:
        clean_document(_document(_page(1, [_block("1", number=0, bbox=FOOTER_BBOX)])))

    assert "清洗后没有正文" in exc_info.value.message


def test_drop_headers_false_keeps_layout_blocks() -> None:
    result = clean_document(
        _document(
            _page(
                1,
                [
                    _block("1", number=0, bbox=FOOTER_BBOX),
                    _block("正文", number=1),
                ],
            )
        ),
        drop_headers=False,
    )

    assert result.stats.dropped_blocks == 0
    assert [block.text for block in result.document.pages[0].blocks] == ["1", "正文"]


def test_notes_keep_their_line_breaks() -> None:
    # PPT 备注里每行是一个要点，合并会把要点粘成一句 —— 这是 block_kind 存在的理由。
    result = clean_document(_document(_page(1, [_block("要点一\n要点二", number=0, kind="notes")])))

    assert result.document.pages[0].blocks[0].text == "要点一\n要点二"
    assert result.stats.merged_lines == 0


def test_convert_tables_false_keeps_tsv() -> None:
    result = clean_document(
        _document(_page(1, [_block("a\tb", number=0, kind="table")])),
        convert_tables=False,
    )

    assert result.stats.tables_converted == 0
    assert result.document.pages[0].blocks[0].text == "a\tb"


def test_stats_as_dict_has_stable_keys() -> None:
    result = clean_document(_document(_page(1, [_block("正文", number=0)])))

    assert set(result.stats.as_dict()) == {
        "chars_before",
        "chars_after",
        "chars_removed",
        "dropped_blocks",
        "merged_lines",
        "tables_converted",
        "headings_inferred",
        "symbols_normalized",
    }
    assert result.stats.chars_removed == 0


def test_nul_bytes_are_removed_before_reaching_the_database() -> None:
    # 端到端：解析结果里带 NUL，清洗之后必须一个都不剩（否则 INSERT 会失败）。
    document = _document(_page(1, [_block("正文" + chr(0) + "带 NUL 的段落", number=1)]))

    result = clean_document(document)

    assert chr(0) not in result.document.text
    assert "正文带 NUL 的段落" in result.document.text

"""W4-D3：标题层级 → 章节路径（`chunks.section` 的来源）。"""

from __future__ import annotations

from collections.abc import Sequence

from lab.rag.structure import build_outline
from lab.rag.types import BBox, ParsedDocument, ParsedPage, TextBlock

BODY_BBOX: BBox = (72.0, 300.0, 523.0, 500.0)


def _block(text: str, *, number: int, heading_level: int = 0) -> TextBlock:
    return TextBlock(
        text=text,
        bbox=BODY_BBOX,
        block_number=number,
        heading_level=heading_level,
    )


def _page(number: int, blocks: Sequence[TextBlock]) -> ParsedPage:
    return ParsedPage(page_number=number, width=595.0, height=842.0, blocks=tuple(blocks))


def _document(*pages: ParsedPage) -> ParsedDocument:
    return ParsedDocument(source_name="probe.pdf", doc_type="pdf", pages=tuple(pages))


def test_nested_headings_build_breadcrumb_paths() -> None:
    outline = build_outline(
        _document(
            _page(
                1,
                [
                    _block("第 1 章 总则", number=0, heading_level=1),
                    _block("正文一", number=1),
                    _block("1.1 适用范围", number=2, heading_level=2),
                    _block("正文二", number=3),
                ],
            )
        )
    )

    assert [node.path for node in outline.nodes] == [
        "第 1 章 总则",
        "第 1 章 总则 > 1.1 适用范围",
    ]
    # 标题块自己归到自己这一节，正文归最近的那个标题。
    assert outline.path_at(1, 0) == "第 1 章 总则"
    assert outline.path_at(1, 1) == "第 1 章 总则"
    assert outline.path_at(1, 3) == "第 1 章 总则 > 1.1 适用范围"


def test_level_jump_does_not_insert_placeholders() -> None:
    # 从 1 级直接跳到 3 级时，路径就是 `A > C`。
    # 补一个"未命名"的 2 级会制造文档里不存在的结构，反而误导检索。
    outline = build_outline(
        _document(
            _page(
                1,
                [
                    _block("A", number=0, heading_level=1),
                    _block("C", number=1, heading_level=3),
                    _block("正文", number=2),
                ],
            )
        )
    )

    assert outline.nodes[-1].path == "A > C"
    assert outline.path_at(1, 2) == "A > C"


def test_blocks_before_first_heading_have_no_section() -> None:
    # 封面、目录、摘要开头这些块确实不属于任何章节；`chunks.section` 允许 NULL。
    outline = build_outline(
        _document(
            _page(
                1,
                [
                    _block("封面标题", number=0),
                    _block("第 1 章 总则", number=1, heading_level=1),
                ],
            )
        )
    )

    assert outline.path_at(1, 0) is None
    assert outline.path_at(1, 1) == "第 1 章 总则"


def test_document_without_headings_has_empty_outline() -> None:
    outline = build_outline(_document(_page(1, [_block("正文", number=0)])))

    assert outline.nodes == ()
    assert outline.path_count == 0
    assert outline.path_at(1, 0) is None


def test_paths_are_deduplicated_in_first_seen_order() -> None:
    outline = build_outline(
        _document(
            _page(
                1,
                [
                    _block("A", number=0, heading_level=1),
                    _block("A2", number=1, heading_level=2),
                    _block("B", number=2, heading_level=1),
                ],
            )
        )
    )

    assert outline.paths() == ("A", "A > A2", "B")
    assert outline.path_count == 3
    assert outline.titles() == ("A", "A2", "B")


def test_outline_spans_multiple_pages() -> None:
    outline = build_outline(
        _document(
            _page(1, [_block("第 1 章 总则", number=0, heading_level=1)]),
            _page(2, [_block("正文跨页", number=0)]),
        )
    )

    assert outline.nodes[0].page_number == 1
    assert outline.path_at(2, 0) == "第 1 章 总则"

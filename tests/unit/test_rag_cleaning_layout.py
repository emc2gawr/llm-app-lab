"""W4-D3：去页眉/页脚/页码（靠 bbox + 跨页重复，纯函数）。"""

from __future__ import annotations

from collections.abc import Sequence

from lab.rag.cleaning.layout import strip_headers
from lab.rag.types import BBox, BlockKind, ParsedDocument, ParsedPage, TextBlock

#: A4 高度 842pt：上下 8% 边缘带分别是 y1 <= 67.4 和 y0 >= 774.6。
HEADER_BBOX: BBox = (72.0, 10.0, 523.0, 30.0)
FOOTER_BBOX: BBox = (72.0, 800.0, 523.0, 830.0)
BODY_BBOX: BBox = (72.0, 300.0, 523.0, 500.0)


def _block(
    text: str,
    *,
    number: int,
    bbox: BBox = BODY_BBOX,
    kind: BlockKind = "text",
) -> TextBlock:
    return TextBlock(text=text, bbox=bbox, block_number=number, block_kind=kind)


def _page(number: int, blocks: Sequence[TextBlock], *, height: float = 842.0) -> ParsedPage:
    return ParsedPage(page_number=number, width=595.0, height=height, blocks=tuple(blocks))


def _document(*pages: ParsedPage) -> ParsedDocument:
    return ParsedDocument(source_name="probe.pdf", doc_type="pdf", pages=tuple(pages))


def test_repeated_header_is_dropped_on_every_page() -> None:
    pages = tuple(
        _page(
            number,
            [
                _block("内部资料 请勿外传", number=0, bbox=HEADER_BBOX),
                _block(f"正文第 {number} 页", number=1, bbox=BODY_BBOX),
            ],
        )
        for number in (1, 2, 3)
    )
    kept_pages, dropped = strip_headers(_document(*pages))

    assert [len(page.blocks) for page in kept_pages] == [1, 1, 1]
    assert len(dropped) == 3
    assert {item.reason for item in dropped} == {"repeated_header"}
    assert dropped[0].text == "内部资料 请勿外传"


def test_page_number_footer_is_dropped_without_repetition() -> None:
    # 页码每页都不一样，"重复"这条规则救不了它，所以页码单独一条规则。
    pages = (
        _page(
            1, [_block("1", number=0, bbox=FOOTER_BBOX), _block("正文", number=1, bbox=BODY_BBOX)]
        ),
        _page(
            2,
            [
                _block("第 2 页", number=0, bbox=FOOTER_BBOX),
                _block("正文", number=1, bbox=BODY_BBOX),
            ],
        ),
    )
    kept_pages, dropped = strip_headers(_document(*pages))

    assert [len(page.blocks) for page in kept_pages] == [1, 1]
    assert {item.reason for item in dropped} == {"page_number"}


def test_single_page_document_keeps_unrepeated_header() -> None:
    # 单页没有"重复"证据，宁可保留也不误删。
    kept_pages, dropped = strip_headers(
        _document(
            _page(
                1,
                [
                    _block("内部资料 请勿外传", number=0, bbox=HEADER_BBOX),
                    _block("正文", number=1, bbox=BODY_BBOX),
                ],
            )
        )
    )

    assert len(kept_pages[0].blocks) == 2
    assert dropped == ()


def test_flow_bbox_from_word_is_never_treated_as_header() -> None:
    # Word 的 bbox 是流式的（y1 == y0），拿它去判"在页面顶部"会误删正文第一段。
    flow: BBox = (0.0, 0.0, 595.0, 0.0)
    pages = tuple(
        _page(number, [_block("第三条 本办法自发布之日起施行", number=0, bbox=flow)])
        for number in (1, 2)
    )
    kept_pages, dropped = strip_headers(_document(*pages))

    assert dropped == ()
    assert [len(page.blocks) for page in kept_pages] == [1, 1]


def test_header_with_changing_numbers_still_matches() -> None:
    # 期号每期都变，但抹掉数字后是同一条页眉。
    pages = (
        _page(
            1,
            [
                _block("2026 年 第 1 期", number=0, bbox=HEADER_BBOX),
                _block("正文一", number=1, bbox=BODY_BBOX),
            ],
        ),
        _page(
            2,
            [
                _block("2026 年 第 2 期", number=0, bbox=HEADER_BBOX),
                _block("正文二", number=1, bbox=BODY_BBOX),
            ],
        ),
    )
    _, dropped = strip_headers(_document(*pages))

    assert len(dropped) == 2
    assert {item.reason for item in dropped} == {"repeated_header"}


def test_long_edge_block_is_not_treated_as_header() -> None:
    # 超过 120 字符的边缘块大概率是"正文和页眉挤在同一个视觉块里"，不能删。
    long_text = "字" * 130
    kept_pages, dropped = strip_headers(
        _document(
            _page(
                1,
                [
                    _block(long_text, number=0, bbox=HEADER_BBOX),
                    _block("正文", number=1, bbox=BODY_BBOX),
                ],
            )
        )
    )

    assert dropped == ()
    assert len(kept_pages[0].blocks) == 2

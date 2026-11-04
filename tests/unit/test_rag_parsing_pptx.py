"""pptx 解析器的单元测试。

和 docx 一样，样例全部现造。PPT 的两个关键断言是"一张幻灯片 = 一页"和
"标题占位符 = heading_level 1"，这两条决定了 D3 能不能按标题切。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image as PilImage
from pptx import Presentation
from pptx.presentation import Presentation as PptxPresentation
from pptx.slide import Slide
from pptx.util import Inches

from lab.rag.errors import EmptyTextLayerError, ParseError
from lab.rag.parsing import parse_document
from lab.rag.parsing.pptx import parse_pptx

# 默认模板的布局：0 = 标题幻灯片，1 = 标题和内容
_LAYOUT_TITLE_ONLY = 0
_LAYOUT_TITLE_AND_CONTENT = 1


def _new_presentation() -> PptxPresentation:
    return Presentation()


def _add_slide(presentation: PptxPresentation, layout_index: int) -> Slide:
    return presentation.slides.add_slide(presentation.slide_layouts[layout_index])


def _set_title(slide: Slide, text: str) -> None:
    title = slide.shapes.title
    assert title is not None, "布局里必须要有标题占位符"
    title.text = text


def _set_notes(slide: Slide, text: str) -> None:
    frame = slide.notes_slide.notes_text_frame
    assert frame is not None
    frame.text = text


def test_each_slide_is_one_page(tmp_path: Path) -> None:
    presentation = _new_presentation()
    first = _add_slide(presentation, _LAYOUT_TITLE_AND_CONTENT)
    _set_title(first, "第一页")
    first.placeholders[1].text = "第一页正文"
    second = _add_slide(presentation, _LAYOUT_TITLE_AND_CONTENT)
    _set_title(second, "第二页")
    second.placeholders[1].text = "第二页正文"
    path = tmp_path / "two-slides.pptx"
    presentation.save(str(path))

    parsed = parse_pptx(path)

    assert parsed.page_count == 2
    assert [page.page_number for page in parsed.pages] == [1, 2]
    assert "第二页正文" in parsed.pages[1].text
    assert parsed.meta["slide_count"] == "2"
    assert parsed.meta["page_mode"] == "native"


def test_title_placeholder_becomes_heading(tmp_path: Path) -> None:
    presentation = _new_presentation()
    slide = _add_slide(presentation, _LAYOUT_TITLE_AND_CONTENT)
    _set_title(slide, "第三章 数据治理")
    slide.placeholders[1].text = "正文"
    path = tmp_path / "title.pptx"
    presentation.save(str(path))

    parsed = parse_pptx(path)

    first_block = parsed.pages[0].blocks[0]
    assert first_block.heading_level == 1
    assert first_block.is_heading
    assert first_block.text == "第三章 数据治理"
    assert parsed.heading_count == 1


def test_content_paragraphs_are_separate_blocks(tmp_path: Path) -> None:
    presentation = _new_presentation()
    slide = _add_slide(presentation, _LAYOUT_TITLE_AND_CONTENT)
    _set_title(slide, "要点")
    frame = slide.placeholders[1].text_frame
    frame.text = "第一点"
    second = frame.add_paragraph()
    second.text = "第二点（缩进）"
    second.level = 1
    path = tmp_path / "paragraphs.pptx"
    presentation.save(str(path))

    parsed = parse_pptx(path)

    texts = [block.text for block in parsed.pages[0].blocks]
    assert texts == ["要点", "第一点", "第二点（缩进）"]
    assert all(block.heading_level == 0 for block in parsed.pages[0].blocks[1:])


def test_speaker_notes_become_notes_blocks(tmp_path: Path) -> None:
    """备注是 RAG 的额外素材，但要能和幻灯片正文区分开（否则引用会把备注当原文）。"""
    presentation = _new_presentation()
    slide = _add_slide(presentation, _LAYOUT_TITLE_AND_CONTENT)
    _set_title(slide, "缺口分析")
    slide.placeholders[1].text = "缺口 1200 亿"
    _set_notes(slide, "备注：这里要强调口径是 2026 年一季度")
    path = tmp_path / "notes.pptx"
    presentation.save(str(path))

    parsed = parse_pptx(path)

    notes = [block for block in parsed.pages[0].blocks if block.block_kind == "notes"]
    assert len(notes) == 1
    assert "口径" in notes[0].text


def test_table_is_flattened_with_tabs(tmp_path: Path) -> None:
    presentation = _new_presentation()
    slide = _add_slide(presentation, _LAYOUT_TITLE_AND_CONTENT)
    _set_title(slide, "数据表")
    frame = slide.shapes.add_table(
        rows=2, cols=2, left=Inches(1), top=Inches(2), width=Inches(4), height=Inches(1)
    )
    table = frame.table
    table.cell(0, 0).text = "指标"
    table.cell(0, 1).text = "值"
    table.cell(1, 0).text = "缺口"
    table.cell(1, 1).text = "1200"
    path = tmp_path / "table.pptx"
    presentation.save(str(path))

    parsed = parse_pptx(path)

    table_blocks = [block for block in parsed.pages[0].blocks if block.block_kind == "table"]
    assert len(table_blocks) == 1
    assert table_blocks[0].text == "指标\t值\n缺口\t1200"


def test_slide_size_is_in_points(tmp_path: Path) -> None:
    presentation = _new_presentation()
    slide = _add_slide(presentation, _LAYOUT_TITLE_ONLY)
    _set_title(slide, "尺寸")
    path = tmp_path / "size.pptx"
    presentation.save(str(path))

    parsed = parse_pptx(path)

    page = parsed.pages[0]
    assert (page.width, page.height) == (720.0, 540.0)  # 默认 4:3 模板


def test_image_count_is_reported(tmp_path: Path) -> None:
    image_path = tmp_path / "dot.png"
    PilImage.new("RGB", (8, 8), "white").save(image_path)

    presentation = _new_presentation()
    slide = _add_slide(presentation, _LAYOUT_TITLE_ONLY)
    _set_title(slide, "带图的页")
    slide.shapes.add_picture(str(image_path), Inches(1), Inches(1))
    path = tmp_path / "image.pptx"
    presentation.save(str(path))

    parsed = parse_pptx(path)

    assert parsed.pages[0].image_count == 1


def test_toc_uses_slide_titles(tmp_path: Path) -> None:
    presentation = _new_presentation()
    for index, title in enumerate(["第一部分", "第二部分"], start=1):
        slide = _add_slide(presentation, _LAYOUT_TITLE_AND_CONTENT)
        _set_title(slide, title)
        slide.placeholders[1].text = f"第 {index} 页正文"
    path = tmp_path / "toc.pptx"
    presentation.save(str(path))

    parsed = parse_pptx(path)

    assert [(entry.title, entry.page_number) for entry in parsed.toc] == [
        ("第一部分", 1),
        ("第二部分", 2),
    ]


def test_presentation_without_slides_raises_empty_text_layer(tmp_path: Path) -> None:
    path = tmp_path / "empty.pptx"
    _new_presentation().save(str(path))

    with pytest.raises(EmptyTextLayerError):
        parse_pptx(path)


def test_missing_file_raises_parse_error(tmp_path: Path) -> None:
    with pytest.raises(ParseError):
        parse_pptx(tmp_path / "not-there.pptx")


def test_broken_package_raises_parse_error(tmp_path: Path) -> None:
    path = tmp_path / "broken.pptx"
    path.write_bytes(b"not a zip at all")

    with pytest.raises(ParseError) as exc_info:
        parse_pptx(path)

    assert exc_info.value.code == "parse_error"


def test_parse_document_dispatches_pptx(tmp_path: Path) -> None:
    presentation = _new_presentation()
    slide = _add_slide(presentation, _LAYOUT_TITLE_ONLY)
    _set_title(slide, "分发")
    path = tmp_path / "dispatch.pptx"
    presentation.save(str(path))

    parsed = parse_document(path)

    assert parsed.doc_type == "pptx"
    assert parsed.source_name == "dispatch.pptx"

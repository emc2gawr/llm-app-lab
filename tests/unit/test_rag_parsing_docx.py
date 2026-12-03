"""docx 解析器的单元测试。

所有 .docx 都在 `tmp_path` 里现造，不往仓库塞二进制样本：

- 造出来的结构可控，断言能精确到"哪一段落在第几页"；
- 二进制样本进了仓库就没人敢动，而造一份文档只要几十毫秒；
- 真实语料验证放在 `scripts/parse_report.py`（M3 收口时跑真文件），两者分工明确。
"""

from __future__ import annotations

from pathlib import Path

import docx
import pytest
from docx.document import Document as DocxDocument
from docx.enum.text import WD_BREAK
from docx.oxml import parse_xml

from lab.rag.errors import EmptyTextLayerError, ParseError
from lab.rag.parsing import parse_document
from lab.rag.parsing.docx import parse_docx


def _save(document: DocxDocument, path: Path) -> Path:
    document.save(str(path))
    return path


def test_heading_styles_become_heading_levels(tmp_path: Path) -> None:
    """标题层级来自 Word 样式，而不是正则猜"第X章"。"""
    document = docx.Document()
    document.add_heading("第一部分 背景", level=1)
    document.add_paragraph("正文第一段")
    document.add_heading("1.1 现状", level=2)
    document.add_paragraph("正文第二段")
    path = _save(document, tmp_path / "headings.docx")

    parsed = parse_docx(path)

    levels = [block.heading_level for page in parsed.pages for block in page.blocks]
    assert levels == [1, 0, 2, 0]
    assert parsed.heading_count == 2
    headings = [block for page in parsed.pages for block in page.blocks if block.is_heading]
    assert [block.text for block in headings] == ["第一部分 背景", "1.1 现状"]


def test_body_iteration_keeps_paragraph_table_order(tmp_path: Path) -> None:
    """`doc.paragraphs` 看不到表格、`doc.tables` 丢了顺序，所以必须走 body 迭代。"""
    document = docx.Document()
    document.add_paragraph("表格之前")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "指标"
    table.cell(0, 1).text = "值"
    table.cell(1, 0).text = "缺口"
    table.cell(1, 1).text = "1200"
    document.add_paragraph("表格之后")
    path = _save(document, tmp_path / "order.docx")

    parsed = parse_docx(path)

    blocks = [block for page in parsed.pages for block in page.blocks]
    assert [block.block_kind for block in blocks] == ["text", "table", "text"]
    assert [block.text for block in blocks][0] == "表格之前"
    assert blocks[1].text == "指标\t值\n缺口\t1200"
    assert blocks[2].text == "表格之后"


def test_table_uses_tabs_for_cells_and_newlines_for_rows(tmp_path: Path) -> None:
    """表格先"拍平"成可逆的文本；转 Markdown 是 D3 的事，不是解析器的事。"""
    document = docx.Document()
    table = document.add_table(rows=2, cols=3)
    for column, value in enumerate(["甲", "乙", "丙"]):
        table.cell(0, column).text = value
    for column, value in enumerate(["1", "2", "3"]):
        table.cell(1, column).text = value
    path = _save(document, tmp_path / "table.docx")

    parsed = parse_docx(path)

    table_block = parsed.pages[0].blocks[0]
    assert table_block.block_kind == "table"
    assert table_block.text == "甲\t乙\t丙\n1\t2\t3"


def test_explicit_page_break_starts_new_page(tmp_path: Path) -> None:
    """Word 的"插入分页符"是一个没有文字的段落 —— 不能被"跳过空段落"吞掉。"""
    document = docx.Document()
    document.add_paragraph("第一页的内容")
    document.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    document.add_paragraph("第二页的内容")
    path = _save(document, tmp_path / "break.docx")

    parsed = parse_docx(path)

    assert parsed.page_count == 2
    assert parsed.pages[0].text == "第一页的内容"
    assert parsed.pages[1].text == "第二页的内容"
    assert [page.page_number for page in parsed.pages] == [1, 2]


def test_page_break_before_attribute_is_honoured(tmp_path: Path) -> None:
    """`<w:pageBreakBefore/>`（段前分页）也要认，标题上很常见。"""
    document = docx.Document()
    document.add_paragraph("第一页")
    second = document.add_paragraph()
    second.paragraph_format.page_break_before = True
    second.add_run("第二页")
    path = _save(document, tmp_path / "break-before.docx")

    parsed = parse_docx(path)

    assert parsed.page_count == 2
    assert parsed.pages[1].text == "第二页"


def test_long_document_is_split_by_char_budget(tmp_path: Path) -> None:
    """没有分页符的长文档按字符预算切虚拟页（3000 字/页）。"""
    document = docx.Document()
    document.add_paragraph("一" * 2000)
    document.add_paragraph("二" * 2000)
    document.add_paragraph("三" * 500)
    path = _save(document, tmp_path / "long.docx")

    parsed = parse_docx(path)

    # 前两段合计 4000 字超过预算 → 第 2 段后翻页；第 3 段单独一页
    assert parsed.page_count == 2
    assert len(parsed.pages[0].blocks) == 2
    assert parsed.pages[1].blocks[0].text == "三" * 500


def test_page_size_comes_from_section_in_points(tmp_path: Path) -> None:
    """python-docx 给的是 EMU/Twips，统一换算成 point。"""
    document = docx.Document()
    document.add_paragraph("内容")
    path = _save(document, tmp_path / "size.docx")

    parsed = parse_docx(path)

    page = parsed.pages[0]
    assert 500 < page.width < 700  # 默认模板 Letter：612pt
    assert 700 < page.height < 900  # 792pt


def test_docx_bbox_is_flow_style(tmp_path: Path) -> None:
    """docx 段落没有版式坐标：bbox 表示"水平占满整行、垂直未知"。"""
    document = docx.Document()
    document.add_paragraph("一句话")
    path = _save(document, tmp_path / "bbox.docx")

    parsed = parse_docx(path)

    block = parsed.pages[0].blocks[0]
    assert block.bbox == (0.0, 0.0, parsed.pages[0].width, 0.0)


def test_toc_is_built_from_headings_with_page_numbers(tmp_path: Path) -> None:
    """docx 没有书签，标题 + 虚拟页号拼出大纲。"""
    document = docx.Document()
    document.add_heading("第一章 总则", level=1)
    document.add_paragraph("正文")
    document.add_heading("1.1 适用范围", level=2)
    path = _save(document, tmp_path / "toc.docx")

    parsed = parse_docx(path)

    assert [(entry.level, entry.title, entry.page_number) for entry in parsed.toc] == [
        (1, "第一章 总则", 1),
        (2, "1.1 适用范围", 1),
    ]


def test_meta_comes_from_core_properties(tmp_path: Path) -> None:
    document = docx.Document()
    document.add_paragraph("有元数据的文档")
    document.core_properties.title = "企业知识库建设方案"
    document.core_properties.author = "测试作者"
    path = _save(document, tmp_path / "meta.docx")

    parsed = parse_docx(path)

    assert parsed.meta["title"] == "企业知识库建设方案"
    assert parsed.meta["author"] == "测试作者"
    assert parsed.meta["page_mode"] == "synthetic"
    assert parsed.meta["image_count"] == "0"


def test_empty_document_raises_empty_text_layer(tmp_path: Path) -> None:
    """只有空段落的 Word 必须显式失败，不能往库里塞空切片。"""
    path = _save(docx.Document(), tmp_path / "empty.docx")

    with pytest.raises(EmptyTextLayerError) as exc_info:
        parse_docx(path)

    assert exc_info.value.code == "empty_text_layer"


def test_missing_file_raises_parse_error(tmp_path: Path) -> None:
    with pytest.raises(ParseError):
        parse_docx(tmp_path / "not-there.docx")


def test_broken_package_raises_parse_error(tmp_path: Path) -> None:
    """下载被截断、`.doc` 改名成 `.docx` 这类坏包要收口成 ParseError。"""
    path = tmp_path / "broken.docx"
    path.write_bytes(b"this is definitely not a zip package")

    with pytest.raises(ParseError) as exc_info:
        parse_docx(path)

    assert exc_info.value.code == "parse_error"
    assert "无法打开 Word 文件" in exc_info.value.message


def test_parse_document_dispatches_docx(tmp_path: Path) -> None:
    document = docx.Document()
    document.add_paragraph("分发测试")
    path = _save(document, tmp_path / "dispatch.docx")

    parsed = parse_document(path)

    assert parsed.doc_type == "docx"
    assert parsed.source_name == "dispatch.docx"


def test_omml_math_text_is_kept(tmp_path: Path) -> None:
    """公式里的 `m:t` 不能丢：丢了切片就只剩「内外半径分别为和」这种残句。"""
    document = docx.Document()
    paragraph = document.add_paragraph("内外半径分别为")
    paragraph._p.append(
        parse_xml(
            '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
            "<m:r><m:t>R1</m:t></m:r></m:oMath>"
        )
    )
    paragraph.add_run(" 和 R2。")
    path = _save(document, tmp_path / "math.docx")

    parsed = parse_docx(path)

    text = "".join(block.text for page in parsed.pages for block in page.blocks)
    assert "内外半径分别为R1 和 R2。" in text

"""PDF 解析的单元测试。

这里所有 PDF 都是**在测试里现生成**的（pymupdf 自己写），不往仓库里塞二进制：
- 仓库不膨胀、diff 可读；
- 每种"脏"（页眉页脚 / 双栏 / 扫描件 / 坏文件）都是代码写出来的，能精确控制。

真实脏 PDF 不走单测 —— 它们在 `E:/learn/_corpus/`（不进 git），由 D6 的验收脚本跑。

覆盖的核心契约：
1. 页码 1-based 且与物理页一致（将来直接进 `chunks.page`）；
2. 解析阶段**不做清洗**，页眉页脚原样留（D3 才有权删）；
3. bbox 保留（D3 判双栏/页眉的唯一依据）；
4. 失败分得清：坏文件 / 加密 / 无文字层是三种不同错误。
"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from lab.rag.errors import (
    EmptyTextLayerError,
    EncryptedDocumentError,
    ParseError,
    UnsupportedFormatError,
)
from lab.rag.parsing import parse_document
from lab.rag.parsing.pdf import parse_pdf

_AES_256 = pymupdf.mupdf.PDF_ENCRYPT_AES_256
"""加密方式常量只暴露在 `pymupdf.mupdf` 子模块里（顶层存根没列），值是 5 = AES-256。"""


def _write_pdf(path: Path, pages: list[list[str]], *, fontname: str = "helv") -> Path:
    """现造一份 PDF：每页按顺序把字符串打在 (72, 72+20n)。"""
    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page()
        y = 72.0
        for line in lines:
            page.insert_text((72.0, y), line, fontsize=12, fontname=fontname)
            y += 20.0
    doc.save(path)
    doc.close()
    return path


def test_preserves_page_numbers_starting_at_one(tmp_path: Path) -> None:
    pdf = _write_pdf(tmp_path / "simple.pdf", [["page one"], ["page two"], ["page three"]])

    doc = parse_pdf(pdf)

    assert doc.doc_type == "pdf"
    assert doc.source_name == "simple.pdf"
    assert doc.page_count == 3
    assert [page.page_number for page in doc.pages] == [1, 2, 3]
    assert "page two" in doc.pages[1].text
    assert doc.pages[0].width > 0 and doc.pages[0].height > 0


def test_meta_and_toc_are_extracted(tmp_path: Path) -> None:
    path = tmp_path / "meta.pdf"
    raw = pymupdf.open()
    raw.new_page().insert_text((72, 72), "first", fontsize=12)
    raw.new_page().insert_text((72, 72), "second", fontsize=12)
    raw.set_metadata({"title": "Equipment Manual", "author": "qa-bot", "producer": "pymupdf"})
    raw.set_toc([[1, "Chapter 1", 1], [2, "Section 1.1", 2]])
    raw.save(path)
    raw.close()

    doc = parse_pdf(path)

    assert doc.meta["title"] == "Equipment Manual"
    assert doc.meta["author"] == "qa-bot"
    assert [(e.level, e.title, e.page_number) for e in doc.toc] == [
        (1, "Chapter 1", 1),
        (2, "Section 1.1", 2),
    ]


def test_cjk_text_is_extracted(tmp_path: Path) -> None:
    # 语料是中文的，这一步必须验：PyMuPDF 的内置 CJK 字体用 "china-s"。
    pdf = _write_pdf(tmp_path / "cjk.pdf", [["中文测试段落：企业知识库"]], fontname="china-s")

    doc = parse_pdf(pdf)

    assert "中文测试段落" in doc.pages[0].text
    assert doc.text_length > 0


def test_header_and_footer_are_kept_verbatim(tmp_path: Path) -> None:
    # M2 的契约就是"不清洗"：页眉页脚必须还在，否则 D3 就没东西可删了。
    pdf = _write_pdf(
        tmp_path / "header_footer.pdf",
        [["ACME 内部资料", "正文第一段", "第 1 页 / 共 2 页"]],
        fontname="china-s",
    )

    doc = parse_pdf(pdf)
    text = doc.pages[0].text

    assert "ACME 内部资料" in text
    assert "正文第一段" in text
    assert "共 2 页" in text
    assert len(doc.pages[0].blocks) >= 3


def test_two_column_layout_keeps_block_geometry(tmp_path: Path) -> None:
    # 双栏页：左右两栏的 x 区间不能重叠，这是 D3 重排阅读顺序的唯一依据。
    path = tmp_path / "two_column.pdf"
    raw = pymupdf.open()
    page = raw.new_page()
    for y, text in ((100.0, "左栏第一行"), (120.0, "左栏第二行")):
        page.insert_text((72.0, y), text, fontsize=11, fontname="china-s")
    for y, text in ((100.0, "右栏第一行"), (120.0, "右栏第二行")):
        page.insert_text((320.0, y), text, fontsize=11, fontname="china-s")
    raw.save(path)
    raw.close()

    doc = parse_pdf(path)
    blocks = doc.pages[0].blocks

    left = [b for b in blocks if b.bbox[0] < 300]
    right = [b for b in blocks if b.bbox[0] >= 300]
    assert left and right
    assert max(b.bbox[2] for b in left) <= min(b.bbox[0] for b in right)
    assert all(len(block.bbox) == 4 for block in blocks)


def test_lines_inside_one_block_are_joined(tmp_path: Path) -> None:
    # 用 insert_textbox（一次调用的多行）才能造出"一个 block 里两行"；
    # insert_text 每调一次就是新 block，那是 PyMuPDF 的排版行为，不是我们要测的拼接逻辑。
    path = tmp_path / "lines.pdf"
    raw = pymupdf.open()
    page = raw.new_page()
    page.insert_textbox(pymupdf.Rect(72, 72, 400, 250), "first line\nsecond line", fontsize=12)
    raw.save(path)
    raw.close()

    doc = parse_pdf(path)
    blocks = doc.pages[0].blocks

    assert len(blocks) == 1
    assert blocks[0].text == "first line\nsecond line"


def test_image_only_page_is_flagged_but_document_still_parses(tmp_path: Path) -> None:
    path = tmp_path / "mixed.pdf"
    raw = pymupdf.open()
    raw.new_page().insert_text((72, 72), "text page", fontsize=12)
    image_page = raw.new_page()
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40))
    image_page.insert_image(pymupdf.Rect(50, 50, 250, 250), pixmap=pixmap)
    raw.save(path)
    raw.close()

    doc = parse_pdf(path)

    assert doc.pages[0].is_empty is False
    assert doc.pages[1].is_empty is True
    assert doc.pages[1].image_count == 1
    assert doc.pages[0].image_count == 0


def test_all_pages_without_text_raises_empty_text_layer(tmp_path: Path) -> None:
    path = tmp_path / "scan.pdf"
    raw = pymupdf.open()
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40))
    for _ in range(2):
        raw.new_page().insert_image(pymupdf.Rect(50, 50, 250, 250), pixmap=pixmap)
    raw.save(path)
    raw.close()

    with pytest.raises(EmptyTextLayerError) as exc_info:
        parse_pdf(path)

    assert exc_info.value.code == "empty_text_layer"
    assert "OCR" in (exc_info.value.detail or "")


def test_encrypted_pdf_raises(tmp_path: Path) -> None:
    plain = _write_pdf(tmp_path / "plain.pdf", [["secret"]])
    encrypted = tmp_path / "encrypted.pdf"
    raw = pymupdf.open(plain)
    raw.save(encrypted, encryption=_AES_256, user_pw="u", owner_pw="o")
    raw.close()

    with pytest.raises(EncryptedDocumentError) as exc_info:
        parse_pdf(encrypted)

    assert exc_info.value.code == "encrypted_document"


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ParseError) as exc_info:
        parse_pdf(tmp_path / "nope.pdf")

    assert "文件不存在" in exc_info.value.message


@pytest.mark.parametrize("payload", [b"", b"%PDF-1.4\nthis is not a real pdf body"])
def test_broken_file_raises_parse_error(tmp_path: Path, payload: bytes) -> None:
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(payload)

    with pytest.raises(ParseError) as exc_info:
        parse_pdf(broken)

    assert exc_info.value.code == "parse_error"
    assert exc_info.value.detail


def test_document_aggregate_helpers(tmp_path: Path) -> None:
    pdf = _write_pdf(tmp_path / "agg.pdf", [["aaa"], ["bbb"], ["ccc"]])

    doc = parse_pdf(pdf)

    assert doc.page_count == 3
    assert doc.block_count == 3
    assert doc.text_length == len("aaa\n\nbbb\n\nccc")


def test_parse_document_dispatches_pdf(tmp_path: Path) -> None:
    pdf = _write_pdf(tmp_path / "dispatch.pdf", [["hello"]])

    assert parse_document(pdf).page_count == 1


def test_parse_document_rejects_unsupported_suffix(tmp_path: Path) -> None:
    txt = tmp_path / "notes.txt"
    txt.write_text("not a document yet", encoding="utf-8")

    with pytest.raises(UnsupportedFormatError) as exc_info:
        parse_document(txt)

    assert exc_info.value.code == "unsupported_format"
    assert ".txt" in exc_info.value.message

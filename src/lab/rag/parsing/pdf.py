"""PDF 解析：PyMuPDF 抽文字 + 保页码 + 留 bbox。

为什么选 PyMuPDF（`pymupdf`，老名字 `fitz`）：
- 纯 C 实现，抽文本比 pdfplumber 快一个量级，而且**不需要宿主机装 Poppler/Java**；
- `get_text("dict")` 一次给出 block→line→span 三层 + 每层 bbox，
  D3 去页眉页脚、判双栏要的坐标全在里面；
- 自带 `find_tables()`（M4 把表格转 Markdown 时用），不必再引入 camelot/tabula。
代价：**AGPL-3.0**。个人项目和开源仓库用得起；真要商用要么买商业授权，
要么换 pypdfium2（BSD）+ pdfplumber（MIT）的组合 —— 这条记在 `docs/decisions-w4.md`。

版本钉在 `>=1.26,<2`：PyMuPDF 2.x 会把 `pymupdf-layout`（含 onnxruntime，镜像要多 ~200MB）
和 `pymupdf4llm` 一起装进来。W4 用不上它的版式模型，1.26 的 `find_tables()` 已经够。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pymupdf

from lab.rag.errors import EmptyTextLayerError, EncryptedDocumentError, ParseError
from lab.rag.types import BBox, ParsedDocument, ParsedPage, TextBlock, TocEntry

_TEXT_BLOCK = 0
"""`get_text("dict")` 里 blocks 的 type：0 = 文字块，1 = 图片块。"""

_META_KEYS = ("title", "author", "subject", "keywords", "creator", "producer")
"""只取这六个。`metadata` 还返回 format/encryption 等，对检索没用，不进库。"""


def parse_pdf(path: str | Path) -> ParsedDocument:
    """解析一份 PDF。任何失败都抛 `ParseError` 的子类，不把 pymupdf 的异常漏出去。"""
    source = Path(path)
    if not source.is_file():
        raise ParseError(f"文件不存在：{source}")

    try:
        doc = pymupdf.open(source)
    except (RuntimeError, ValueError) as exc:
        # 坏文件 / 空文件 / 假 PDF：pymupdf 抛的是 FileDataError / EmptyFileError，
        # 两者都是 RuntimeError 的子类。这里只包住 open()，不会吞掉后面的逻辑错误。
        raise ParseError(f"无法打开 PDF：{source.name}", detail=str(exc)) from exc

    try:
        if doc.needs_pass:
            raise EncryptedDocumentError(
                f"PDF 有密码，无法解析：{source.name}",
                detail="W4 不猜密码；这类文件在上传接口里应该直接拒收（M7）",
            )
        # 用 load_page(i) 而不是 `for page in doc`：pymupdf 1.28 的类型存根没给 Document
        # 声明 __iter__（运行时其实可迭代），mypy 会报 attr-defined。
        pages = tuple(_parse_page(doc.load_page(index)) for index in range(doc.page_count))
        if all(page.is_empty for page in pages):
            raise EmptyTextLayerError(
                f"PDF 没有文字层：{source.name}",
                detail=f"{len(pages)} 页全是图，多半是扫描件，需要 OCR（M3 接入）",
            )
        return ParsedDocument(
            source_name=source.name,
            doc_type="pdf",
            pages=pages,
            toc=_parse_toc(doc),
            meta=_parse_meta(doc),
        )
    finally:
        doc.close()


def _parse_page(page: pymupdf.Page) -> ParsedPage:
    raw: Any = page.get_text("dict")
    blocks: list[TextBlock] = []
    for block in raw["blocks"]:
        if block["type"] != _TEXT_BLOCK:
            continue
        # 一行里可能被切给多个 span（换字体/换字号），拼回去才是原句。
        text = "\n".join("".join(span["text"] for span in line["spans"]) for line in block["lines"])
        if not text.strip():
            continue
        x0, y0, x1, y1 = block["bbox"]
        blocks.append(
            TextBlock(
                text=text,
                bbox=_bbox(x0, y0, x1, y1),
                block_number=int(block["number"]),
            )
        )
    return ParsedPage(
        page_number=page.number + 1,
        width=float(page.rect.width),
        height=float(page.rect.height),
        blocks=tuple(blocks),
        image_count=len(page.get_images()),
    )


def _bbox(x0: float, y0: float, x1: float, y1: float) -> BBox:
    """统一成 float 元组：pymupdf 返回的是 list，且偶尔是 int（整数坐标的 PDF）。"""
    return (float(x0), float(y0), float(x1), float(y1))


def _parse_toc(doc: pymupdf.Document) -> tuple[TocEntry, ...]:
    entries: list[TocEntry] = []
    for level, title, page_number in doc.get_toc(simple=True):
        # 书签可能指向"文档开头之外"（负数），那种条目不进库，否则 chunks.page 违反 CHECK。
        if int(page_number) < 1:
            continue
        entries.append(
            TocEntry(level=int(level), title=str(title).strip(), page_number=int(page_number))
        )
    return tuple(entries)


def _parse_meta(doc: pymupdf.Document) -> dict[str, str]:
    raw = doc.metadata or {}
    return {key: str(raw[key]) for key in _META_KEYS if raw.get(key)}

"""Word（.docx）解析：python-docx + 顺序遍历 body。

页码是虚拟页（显式分页符或 `_PAGE_CHAR_BUDGET` 字符预算，`meta["page_mode"]="synthetic"`）；
必须用 `doc.element.body.iterchildren()` 保段落/表格交错的真实顺序（paragraphs 跳过表格）；
段落没有版式坐标，bbox 统一 `(0, 0, 页宽, 0)`；标题层级取自样式名（`Heading 1`/`标题 1`）。
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

import docx
from docx.document import Document as DocxDocument
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

from lab.rag.errors import EmptyTextLayerError, ParseError
from lab.rag.types import BBox, BlockKind, ParsedDocument, ParsedPage, TextBlock, TocEntry

# 一页大概能放多少字（中文正文 12pt、A4）。Word 自己按版面算，我们只能估。
_PAGE_CHAR_BUDGET = 3000
_A4_WIDTH_PT = 595.0
_A4_HEIGHT_PT = 842.0

_HEADING_RE = re.compile(r"^(?:Heading|标题)\s*([1-9])$", re.IGNORECASE)
_HEADING_ID_RE = re.compile(r"^Heading([1-9])$", re.IGNORECASE)

#: OMML 公式命名空间：`paragraph.text` 只读 `w:t`，公式里的 `m:t` 会整段丢掉。
_MATH_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_TEXT_TAGS = frozenset({qn("w:t"), f"{_MATH_NS}t"})
_TAB_TAG = qn("w:tab")
_BREAK_TAG = qn("w:br")

_META_KEYS = (
    "title",
    "author",
    "subject",
    "keywords",
    "category",
    "comments",
    "last_modified_by",
)


@dataclass(frozen=True, slots=True)
class _RawBlock:
    """分页前的中间态：一个段落或一张表 + 它前面是否强制翻页。"""

    text: str
    heading_level: int
    kind: BlockKind
    page_break_before: bool


def parse_docx(path: Path) -> ParsedDocument:
    """把 .docx 解析成 `ParsedDocument`。"""
    source = Path(path)
    if not source.is_file():
        raise ParseError(f"文件不存在：{source}")

    try:
        document = docx.Document(str(source))
    except (PackageNotFoundError, zipfile.BadZipFile, ValueError, KeyError) as exc:
        # 坏文件（.doc 改名、下载截断、zip 损坏）统一收口成 ParseError，不漏 lxml/python-docx 内部异常。
        raise ParseError(
            f"无法打开 Word 文件：{source.name}",
            detail=f"{type(exc).__name__}: {exc}",
        ) from exc

    width, height = _page_size(document)
    raw_blocks = _iter_blocks(document)
    if not any(raw.text.strip() for raw in raw_blocks):
        raise EmptyTextLayerError(
            f"Word 里没有任何文字：{source.name}",
            detail="整篇只有图片或空段落；Word 的图片没有文字层，需要 D2 之外的 OCR 流程。",
        )

    pages = _paginate(raw_blocks, width, height)
    toc = _build_toc(pages)
    meta = _parse_meta(document)
    meta["page_mode"] = "synthetic"
    meta["image_count"] = str(len(document.inline_shapes))

    return ParsedDocument(
        source_name=source.name,
        doc_type="docx",
        pages=pages,
        toc=toc,
        meta=meta,
    )


def _iter_blocks(document: DocxDocument) -> list[_RawBlock]:
    """按 body 原生顺序产出段落/表格；分页符用 `pending_break` 挂到下一个有内容的块上。"""
    blocks: list[_RawBlock] = []
    pending_break = False

    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            paragraph = Paragraph(child, document)
            has_break = _has_page_break(paragraph)
            text = _paragraph_text(paragraph).strip()
            if not text:
                pending_break = pending_break or has_break
                continue
            blocks.append(
                _RawBlock(
                    text=text,
                    heading_level=_heading_level(paragraph),
                    kind="text",
                    page_break_before=has_break or pending_break,
                )
            )
            pending_break = False
        elif isinstance(child, CT_Tbl):
            text = _table_text(Table(child, document))
            if not text:
                continue
            blocks.append(
                _RawBlock(
                    text=text,
                    heading_level=0,
                    kind="table",
                    page_break_before=pending_break,
                )
            )
            pending_break = False
        # sectPr（节属性）不需要：它是版面设置，不是内容
    return blocks


def _heading_level(paragraph: Paragraph) -> int:
    """从样式名/样式 ID 里取标题层级；取不到就是 0（正文）。"""
    style = paragraph.style
    if style is None:
        return 0
    for candidate in (style.name, style.style_id):
        if not candidate:
            continue
        match = _HEADING_RE.match(candidate.strip()) or _HEADING_ID_RE.match(candidate.strip())
        if match is not None:
            return int(match.group(1))
    return 0


def _has_page_break(paragraph: Paragraph) -> bool:
    """这一段前面是否强制换页：认 `<w:br w:type="page"/>` 和 `<w:pageBreakBefore/>` 两种写法。"""
    xml = paragraph._p.xml
    return 'w:type="page"' in xml or "pageBreakBefore" in xml


def _paragraph_text(paragraph: Paragraph) -> str:
    """段落全文：连 OMML 公式文本（`m:t`）一起取。

    `paragraph.text` 只读 `w:t`，公式整段消失，切片里就只剩「内外半径分别为和」这种残句。
    """
    parts: list[str] = []
    for node in paragraph._p.iter():
        if node.tag in _TEXT_TAGS:
            if node.text:
                parts.append(node.text)
        elif node.tag == _TAB_TAG:
            parts.append("\t")
        elif node.tag == _BREAK_TAG:
            parts.append("\n")
    return "".join(parts)


def _table_text(table: Table) -> str:
    """表格拍平成文本：格子内空格、格子间 `\t`、行间换行（转 Markdown 留给 D3）。"""
    lines: list[str] = []
    for row in table.rows:
        cells = [cell.text.replace("\r", " ").replace("\n", " ").strip() for cell in row.cells]
        if not any(cells):
            continue
        lines.append("\t".join(cells))
    return "\n".join(lines)


def _page_size(document: DocxDocument) -> tuple[float, float]:
    """取第一页的纸张尺寸（point）；没有就按 A4 兜底。"""
    for section in document.sections:
        width = section.page_width
        height = section.page_height
        if width is not None and height is not None:
            return round(float(width.pt), 1), round(float(height.pt), 1)
    return _A4_WIDTH_PT, _A4_HEIGHT_PT


def _paginate(raw_blocks: list[_RawBlock], width: float, height: float) -> tuple[ParsedPage, ...]:
    """线性块流 → 虚拟页：显式分页符必翻页，字符数超 `_PAGE_CHAR_BUDGET` 也翻页。"""
    pages: list[ParsedPage] = []
    current: list[TextBlock] = []
    current_chars = 0
    page_number = 1

    def flush() -> None:
        nonlocal current, current_chars, page_number
        if not current:
            return
        pages.append(
            ParsedPage(
                page_number=page_number,
                width=width,
                height=height,
                blocks=tuple(current),
            )
        )
        page_number += 1
        current = []
        current_chars = 0

    for raw in raw_blocks:
        if raw.page_break_before and current:
            flush()
        block = TextBlock(
            text=raw.text,
            bbox=_flow_bbox(width),
            block_number=len(current),
            heading_level=raw.heading_level,
            block_kind=raw.kind,
        )
        current.append(block)
        current_chars += len(raw.text)
        if current_chars >= _PAGE_CHAR_BUDGET:
            flush()

    flush()
    return tuple(pages)


def _flow_bbox(width: float) -> BBox:
    """docx 段落没有坐标：水平占满整行、垂直信息缺失（见模块 docstring 第 3 条）。"""
    return (0.0, 0.0, width, 0.0)


def _build_toc(pages: tuple[ParsedPage, ...]) -> tuple[TocEntry, ...]:
    """用标题块 + 所在虚拟页号拼大纲（docx 没有 PDF 那种书签）。"""
    entries: list[TocEntry] = []
    for page in pages:
        for block in page.blocks:
            if block.is_heading:
                entries.append(
                    TocEntry(
                        level=block.heading_level,
                        title=block.text[:120],
                        page_number=page.page_number,
                    )
                )
    return tuple(entries)


def _parse_meta(document: DocxDocument) -> dict[str, str]:
    """Word 的文档属性 → meta。空值不写，免得 meta 里全是空字符串。"""
    properties = document.core_properties
    meta: dict[str, str] = {}
    for key in _META_KEYS:
        value = getattr(properties, key, None)
        text = str(value).strip() if value is not None else ""
        if text:
            meta[key] = text
    return meta

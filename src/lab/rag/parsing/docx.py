"""Word（.docx）解析：python-docx + 顺序遍历 body。

三个和 PDF 不一样的现实约束：

1. **Word 没有"页"的概念，页码是排版结果。** python-docx 不跑排版引擎，拿不到渲染后的分页。
   所以这里的页码是**虚拟页**：遇到显式分页符就翻页，否则按字符预算（`_PAGE_CHAR_BUDGET`）
   估算。`meta["page_mode"] = "synthetic"` 把这个事实写进元数据，D3/D5 不必猜。
   为什么不用 LibreOffice 真渲染：多一个几百 MB 的重依赖 + 一次 subprocess 转 PDF，
   W4 的验收标准是"页码可溯源"，虚拟页足以做到，代价是页码和 Word 里看到的可能差一页。
2. **必须顺序遍历 body。** `doc.paragraphs` 完全跳过表格，`doc.tables` 只看得到表格，
   两者都丢了"段落和表格交错"的真实顺序 —— 而顺序是切片的语义边界。
   `doc.element.body.iterchildren()` 给的是 p / tbl / sectPr 的原生顺序。
3. **段落没有版式坐标。** python-docx 不暴露段落的 y 位置，所以 docx 的 bbox 统一给
   `(0, 0, 页宽, 0)`：水平占满整行、垂直信息缺失。D3 里"按坐标去页眉页脚"只对 PDF 生效
   （Word 的页眉页脚本来就在 `sectPr` 里，body 迭代根本不会读到，不需要坐标清洗）。

标题层级来自样式名（`Heading 1`~`Heading 9`，中文模板可能是 `标题 1`），
而不是正则猜 `第X章` —— 样式是作者显式打的标记，比文本模式可靠得多。
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

import docx
from docx.document import Document as DocxDocument
from docx.opc.exceptions import PackageNotFoundError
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
        # 坏文件（.doc 改名、下载被截断、zip 损坏）都收口成 ParseError，
        # 不让 lxml/python-docx 的内部异常漏到 API 层。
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
    """按 body 里的真实顺序产出段落/表格。

    分页符要特别处理：Word 的"插入分页符"会生成**一个只有分页符、没有文字的段落**，
    如果我们先按"空段落直接跳过"处理，翻页信息就丢了（整份文档压成 1 页）。
    所以用一个 `pending_break` 把分页符"挂"到下一个有内容的块上。
    """
    blocks: list[_RawBlock] = []
    pending_break = False

    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            paragraph = Paragraph(child, document)
            has_break = _has_page_break(paragraph)
            text = paragraph.text.strip()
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
    """这一段前面是否强制换页。

    两种写法都要认：`<w:br w:type="page"/>`（段内分页符，常见于"插入了分页符"）
    和 `<w:pageBreakBefore/>`（段落属性里的"段前分页"，标题常用）。
    """
    xml = paragraph._p.xml
    return 'w:type="page"' in xml or "pageBreakBefore" in xml


def _table_text(table: Table) -> str:
    """表格拍平成文本：格子内用空格、格子间用 `\\t`、行间用换行。

    为什么不用 Markdown：D3 才负责"表格转 Markdown"（需要判表头、处理合并单元格），
    这里只保留可逆的结构信息 —— 制表符分隔是二维表最省事、又不丢边界的表示。
    """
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
    """把线性块流切成"虚拟页"。

    规则只有两条：显式分页符必翻页；字符数超预算就翻页（不让单页无限长）。
    不追求和 Word 的渲染结果逐页一致 —— 追求的是**页码单调、可复现**。
    """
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
    """用标题块 + 它落在的虚拟页号拼一条大纲。

    这是 Word 的"补救"：docx 没有 PDF 那样的书签，但标题样式 + 页码已经够 D5 的
    `chunks.section` 用了。
    """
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

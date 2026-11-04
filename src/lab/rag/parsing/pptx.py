"""PowerPoint（.pptx）解析：python-pptx，一张幻灯片 = 一页。

PPT 是四种格式里最"友好"的，因为它**天生就有页**：`prs.slides` 的序号就是页码，
不需要像 Word 那样估虚拟页、也不需要像 PDF 那样处理双栏乱序。

但 PPT 的坑在别处，这份实现做了三件事：

1. **标题占位符单独标成 heading_level=1。** PPT 的标题就是天然的章节边界，
   D3 的"标题驱动切片"直接吃这个信息；如果当成普通正文，切片会把标题和正文切开。
2. **演讲者备注（notes）当独立块收进来，`block_kind="notes"`。** 备注里往往写着
   正文没有的数字和背景（"这页讲的是 2025 年 Q4 的缺口"），是 RAG 的额外素材；
   但它也不该和正文混在一个块里，否则检索命中后引用会把备注当成幻灯片原文。
3. **一页里块的顺序按形状在 XML 里的顺序**，标题先出。PPT 没有"阅读顺序"的概念，
   形状顺序就是作者插入顺序 —— 比按坐标排更接近作者的表达意图。

形状坐标是真实版面坐标（EMU → point），所以 PPT 的 bbox 可以用于"这页是不是纯图"之类的判断；
但 W4 不用它做清洗（PPT 没有页眉页脚的概念）。
"""

from __future__ import annotations

import zipfile
from pathlib import Path

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.exc import PackageNotFoundError
from pptx.presentation import Presentation as PptxPresentation
from pptx.shapes.autoshape import Shape
from pptx.shapes.base import BaseShape
from pptx.shapes.graphfrm import GraphicFrame
from pptx.slide import Slide
from pptx.table import Table
from pptx.util import Length

from lab.rag.errors import EmptyTextLayerError, ParseError
from lab.rag.types import BBox, ParsedDocument, ParsedPage, TextBlock, TocEntry

# 兜底尺寸：4:3 的 10×7.5 英寸 = 720×540 point
_DEFAULT_WIDTH_PT = 720.0
_DEFAULT_HEIGHT_PT = 540.0

_META_KEYS = (
    "title",
    "author",
    "subject",
    "keywords",
    "category",
    "comments",
    "last_modified_by",
)


def parse_pptx(path: Path) -> ParsedDocument:
    """把 .pptx 解析成 `ParsedDocument`。"""
    source = Path(path)
    if not source.is_file():
        raise ParseError(f"文件不存在：{source}")

    try:
        presentation = Presentation(str(source))
    except (PackageNotFoundError, zipfile.BadZipFile, ValueError, KeyError) as exc:
        raise ParseError(
            f"无法打开 PPT 文件：{source.name}",
            detail=f"{type(exc).__name__}: {exc}",
        ) from exc

    width, height = _slide_size(presentation)
    pages = tuple(
        ParsedPage(
            page_number=index,
            width=width,
            height=height,
            blocks=_slide_blocks(slide),
            image_count=_image_count(slide),
        )
        for index, slide in enumerate(presentation.slides, start=1)
    )

    if not any(not page.is_empty for page in pages):
        raise EmptyTextLayerError(
            f"PPT 里没有任何文字：{source.name}",
            detail="所有幻灯片只有图片/形状没有文本；这类文件需要 OCR（W4-D2 图片链路）。",
        )

    meta = _parse_meta(presentation)
    meta["page_mode"] = "native"
    meta["slide_count"] = str(len(pages))

    return ParsedDocument(
        source_name=source.name,
        doc_type="pptx",
        pages=pages,
        toc=_build_toc(pages),
        meta=meta,
    )


def _slide_blocks(slide: Slide) -> tuple[TextBlock, ...]:
    """一页幻灯片的所有块：标题 → 文本框段落 → 表格 → 备注。"""
    blocks: list[TextBlock] = []

    title_shape = slide.shapes.title
    title_text = title_shape.text.strip() if title_shape is not None else ""
    title_id = title_shape.shape_id if title_shape is not None else None
    if title_shape is not None and title_text:
        blocks.append(
            TextBlock(
                text=title_text,
                bbox=_shape_bbox(title_shape),
                block_number=0,
                heading_level=1,
            )
        )

    for shape in slide.shapes:
        if title_id is not None and shape.shape_id == title_id:
            continue  # 标题已经作为 heading 收过了
        # 表格在 PPT 里是 GraphicFrame，不是普通 Shape（占位符文本框才是 Shape）
        if isinstance(shape, GraphicFrame) and shape.has_table:
            text = _table_text(shape.table)
            if text:
                blocks.append(
                    TextBlock(
                        text=text,
                        bbox=_shape_bbox(shape),
                        block_number=len(blocks),
                        block_kind="table",
                    )
                )
            continue
        if not isinstance(shape, Shape) or not shape.has_text_frame:
            # 图片/连接线/组合形状没有文字帧；图片由 _image_count 单独统计
            continue
        for paragraph in shape.text_frame.paragraphs:
            text = paragraph.text.strip()
            if text:
                blocks.append(
                    TextBlock(text=text, bbox=_shape_bbox(shape), block_number=len(blocks))
                )

    notes = _notes_text(slide)
    if notes:
        blocks.append(
            TextBlock(
                text=notes,
                bbox=(0.0, 0.0, 0.0, 0.0),
                block_number=len(blocks),
                block_kind="notes",
            )
        )
    return tuple(blocks)


def _notes_text(slide: Slide) -> str:
    """演讲者备注（没有备注就是空串）。"""
    if not slide.has_notes_slide:
        return ""
    frame = slide.notes_slide.notes_text_frame
    if frame is None:
        return ""
    return frame.text.strip()


def _table_text(table: Table) -> str:
    """表格拍平：格子内空格、格子间 \\t、行间换行（和 docx 保持同一种表示）。"""
    lines: list[str] = []
    for row in table.rows:
        cells = [cell.text.replace("\r", " ").replace("\n", " ").strip() for cell in row.cells]
        if not any(cells):
            continue
        lines.append("\t".join(cells))
    return "\n".join(lines)


def _shape_bbox(shape: BaseShape) -> BBox:
    """形状框的 EMU 坐标 → point 的 (x0, y0, x1, y1)。

    占位符在个别模板上没有显式框（left/top 为 None），这时退化成 0 面积，
    表示"这块内容存在但没有版面位置"。
    """
    left = shape.left
    top = shape.top
    width = shape.width
    height = shape.height
    if not isinstance(left, Length) or not isinstance(top, Length):
        return (0.0, 0.0, 0.0, 0.0)
    if not isinstance(width, Length) or not isinstance(height, Length):
        return (0.0, 0.0, 0.0, 0.0)
    x0 = round(float(left.pt), 1)
    y0 = round(float(top.pt), 1)
    return (x0, y0, round(x0 + float(width.pt), 1), round(y0 + float(height.pt), 1))


def _image_count(slide: Slide) -> int:
    """这一页有几张图片（判断"纯图页"用）。"""
    return sum(1 for shape in slide.shapes if shape.shape_type == MSO_SHAPE_TYPE.PICTURE)


def _slide_size(presentation: PptxPresentation) -> tuple[float, float]:
    """幻灯片尺寸（point）；缺失按 4:3 兜底。"""
    width = presentation.slide_width
    height = presentation.slide_height
    if isinstance(width, Length) and isinstance(height, Length):
        return round(float(width.pt), 1), round(float(height.pt), 1)
    return _DEFAULT_WIDTH_PT, _DEFAULT_HEIGHT_PT


def _build_toc(pages: tuple[ParsedPage, ...]) -> tuple[TocEntry, ...]:
    """每页第一个 heading 块（也就是标题）作为一条大纲。"""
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
                break
    return tuple(entries)


def _parse_meta(presentation: PptxPresentation) -> dict[str, str]:
    """PPT 的文档属性 → meta。空值不写。"""
    properties = presentation.core_properties
    meta: dict[str, str] = {}
    for key in _META_KEYS:
        value = getattr(properties, key, None)
        text = str(value).strip() if value is not None else ""
        if text:
            meta[key] = text
    return meta

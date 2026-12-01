"""解析器统一输出：`ParsedDocument` / `ParsedPage` / `TextBlock`。

约定：解析阶段不清洗；保留 bbox（去页眉靠 y、判双栏靠 x）；页码 1-based（Word 为
分页符 + 字数预算算出的虚拟页）；`heading_level` 0=正文、1..6=标题。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

DocType = Literal["pdf", "docx", "pptx", "image"]
"""解析器认得的类型。W4-D2 四种全部实现（M2 = pdf，M3 = docx/pptx/image）。"""

BlockKind = Literal["text", "table", "notes"]
"""块的语义。

- `text`：普通正文/标题；
- `table`：表格（`text` 里是"行内部用 \\t 分隔、行之间用换行"的原文）；
- `notes`：PPT 的演讲者备注 —— 它常常包含正文没有的细节，是 RAG 的额外素材。
  kind 会在 D5 落成 `chunks.kind`（D1 的 `w4_0002` 迁移来加这个列）。
"""

BBox = tuple[float, float, float, float]
"""`(x0, y0, x1, y1)`，单位是 point（1/72 英寸）。原点在左上角。"""


@dataclass(frozen=True, slots=True)
class TextBlock:
    """一份文档里的一块内容，带原始坐标。"""

    text: str
    bbox: BBox
    block_number: int
    heading_level: int = 0
    """0 = 正文；1..6 = 标题层级（来自 Word 样式 / PPT 标题占位符）。"""
    block_kind: BlockKind = "text"

    @property
    def is_heading(self) -> bool:
        return self.heading_level > 0


@dataclass(frozen=True, slots=True)
class ParsedPage:
    """一页的解析结果。`page_number` 从 1 开始。"""

    page_number: int
    width: float
    height: float
    blocks: tuple[TextBlock, ...]
    image_count: int = 0

    @property
    def text(self) -> str:
        """本页文字：块之间空一行，块内保持解析器给的换行。"""
        return "\n\n".join(block.text for block in self.blocks)

    @property
    def is_empty(self) -> bool:
        """没有文字层。扫描件（只有图、没有 OCR）就是这种。"""
        return not self.text.strip()


@dataclass(frozen=True, slots=True)
class TocEntry:
    """一条大纲；`page_number` 与 `ParsedPage.page_number` 同义。"""

    level: int
    title: str
    page_number: int


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    """一份文档的解析结果，格式无关。"""

    source_name: str
    """原始文件名，将来写进 `documents.filename`。"""

    doc_type: DocType
    pages: tuple[ParsedPage, ...]
    toc: tuple[TocEntry, ...] = ()
    meta: Mapping[str, str] = field(default_factory=dict)

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def text(self) -> str:
        """全文（跳过空页）。"""
        return "\n\n".join(page.text for page in self.pages if not page.is_empty)

    @property
    def text_length(self) -> int:
        """字符数（不是 token）。"""
        return len(self.text)

    @property
    def block_count(self) -> int:
        return sum(len(page.blocks) for page in self.pages)

    @property
    def heading_count(self) -> int:
        return sum(1 for page in self.pages for block in page.blocks if block.is_heading)

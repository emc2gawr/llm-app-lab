"""各格式解析器共用的中间结构。

为什么要这一层：PDF / Word / PPT / 图片的解析方式差别极大，但下游（清洗、切片、入库）
只应该认识一种形状。这里是"解析器的出口"，也是 D2 验收里"统一 Document"的落点。

四个刻意的设计：

1. **解析阶段不做任何清洗。** 页眉页脚、双栏乱序、散开的表格，全都原样留着。
   清洗是 D3（M4）的事，而且清洗需要 bbox 才知道"这行是不是页眉"。
2. **保留 bbox。** 去页眉靠 y 坐标、判双栏靠 x 区间、判断表格要框线坐标；
   在这里丢掉坐标，下游就再也拿不回来了。Word/PPT 的 bbox 是形状框换算来的，
   语义同样的"位置"，只是精度不如 PDF。
3. **页码 1-based 且必须存在。** 课程要求"元数据完整到页码"，D1 的 `chunks.page`
   是 NOT NULL —— 这里的 `ParsedPage.page_number` 就是它的直接来源。
   PDF 是物理页、PPT 是幻灯片、Word 是**按分页符 + 字数预算算出来的虚拟页**（见 D12）。
4. **标题层级单独带出来。** `heading_level=1..6` 表示标题，0 表示正文。
   D3 的"标题驱动切片"和 D5 的 `chunks.section` 都靠它；从文本里用正则猜 `第X章`
   是最容易出错的做法，而 Word 的样式、PPT 的标题占位符本来就带着这个信息。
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
    """一份文档里的一块内容，带原始坐标。

    "块"的粒度跟随解析器：PyMuPDF 给的是"视觉上的一段"，Word 给的是"一个段落或一张表"，
    PPT 给的是"一个段落或一张表"。D3 会按 `bbox` 的 y 坐标把明显偏离正文区域的块判成页眉/页脚。
    """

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
    """一条大纲。PDF 来自书签，Word/PPT 来自标题或幻灯片标题。

    `page_number` 是 `ParsedPage.page_number`，对 Word 来说是虚拟页（见 D12）。
    """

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
        """全文（跳过空页），用于统计和兜底的分块。"""
        return "\n\n".join(page.text for page in self.pages if not page.is_empty)

    @property
    def text_length(self) -> int:
        """字符数（不是 token）。切片的 token 数在 D4 才算。"""
        return len(self.text)

    @property
    def block_count(self) -> int:
        return sum(len(page.blocks) for page in self.pages)

    @property
    def heading_count(self) -> int:
        return sum(1 for page in self.pages for block in page.blocks if block.is_heading)

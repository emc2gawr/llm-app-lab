"""用坐标（bbox）+ 跨页重复去页眉、页脚和页码。
规则按优先级：边缘带内的页码 → 边缘带内数字归一后跨页重复（阈值 max(2, ceil(页数*30%))）→ 其余保留。
宁漏删不错删；只对有纵向坐标的格式生效：Word 的 bbox 是流式的（y0 == y1），docx 一律跳过。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import replace

from lab.rag.cleaning.report import DroppedBlock
from lab.rag.types import ParsedDocument, ParsedPage, TextBlock

#: 页面上下各 8% 视为边缘带。高度单位 pt（A4 = 842pt），8% ≈ 67pt ≈ 2.4cm，
#: 略大于常见页边距：宁可把紧贴页边的一行也算进候选。
_EDGE_RATIO = 0.08

#: 页眉页脚一般很短。超过这个长度就不当页眉处理（大概率是和正文挤在一块了）。
_MAX_HEADER_CHARS = 120

#: 重复阈值：至少出现在 30% 的页上。
_REPEAT_RATIO = 0.3

#: 页码的几种常见写法：`3`、`- 3 -`、`第 3 页`、`Page 3 of 9`、`3/9`。
_PAGE_NUMBER_RE = re.compile(
    r"^\s*(?:"
    r"[-–—\s]*\d{1,4}[-–—\s]*"
    r"|第\s*\d{1,4}\s*[页頁](?:\s*[，,]?\s*共\s*\d{1,4}\s*[页頁])?"
    r"|page\s*\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?"
    r"|\d{1,4}\s*/\s*\d{1,4}"
    r")\s*$",
    re.IGNORECASE,
)

_DIGITS_RE = re.compile(r"\d+")


def _in_edge_band(block: TextBlock, page: ParsedPage) -> bool:
    """块是不是落在页面上下边缘带里。

    流式 bbox（Word：`y1 == y0`）没有纵向信息，一律返回 False —— 不能拿"y 全 0"去猜页面顶部。
    """
    if page.height <= 0:
        return False
    _, y0, _, y1 = block.bbox
    if y1 <= y0:
        return False
    return y1 <= page.height * _EDGE_RATIO or y0 >= page.height * (1 - _EDGE_RATIO)


def _normalized(text: str) -> str:
    """把数字抹成 `#` 再比：`第 3 页` 和 `第 4 页` 归一后是同一个页眉。"""
    return _DIGITS_RE.sub("#", " ".join(text.split()))


def _repeat_threshold(page_count: int) -> int:
    return max(2, math.ceil(page_count * _REPEAT_RATIO))


def strip_headers(
    document: ParsedDocument,
) -> tuple[tuple[ParsedPage, ...], tuple[DroppedBlock, ...]]:
    """删掉页眉/页脚/页码，返回（新页面元组, 被删清单）。

    返回新页面而不是原地改：`ParsedPage`/`TextBlock` 是 frozen dataclass，可能被多处共享。
    """
    candidates: list[tuple[ParsedPage, TextBlock]] = []
    counter: Counter[str] = Counter()
    for page in document.pages:
        for block in page.blocks:
            if len(block.text) > _MAX_HEADER_CHARS or not _in_edge_band(block, page):
                continue
            candidates.append((page, block))
            counter[_normalized(block.text)] += 1

    threshold = _repeat_threshold(len(document.pages))
    decisions: dict[tuple[int, int], str] = {}
    for page, block in candidates:
        key = (page.page_number, block.block_number)
        if _PAGE_NUMBER_RE.match(block.text):
            decisions[key] = "page_number"
        elif counter[_normalized(block.text)] >= threshold:
            decisions[key] = "repeated_header"

    pages: list[ParsedPage] = []
    dropped: list[DroppedBlock] = []
    for page in document.pages:
        kept: list[TextBlock] = []
        for block in page.blocks:
            reason = decisions.get((page.page_number, block.block_number))
            if reason is None:
                kept.append(block)
            else:
                dropped.append(
                    DroppedBlock(
                        page_number=page.page_number,
                        block_number=block.block_number,
                        text=" ".join(block.text.split())[:80],
                        reason=reason,
                    )
                )
        pages.append(replace(page, blocks=tuple(kept)))
    return tuple(pages), tuple(dropped)

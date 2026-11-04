"""D3：用版式信息去掉页眉、页脚和页码。

为什么这件事必须靠坐标：

    文本流是"平铺"的，页眉和正文看起来一模一样都是字。
    唯一稳定的区分是**位置**（页面顶部/底部窄带）+ **跨页重复**（每页都有同一句话）。
    所以 D2 在 `TextBlock` 里保存了 bbox，就是为这一刻。

三条判断规则（按优先级）：

1. **页码**：位于边缘带、文本就是一个数字/`第 N 页`/`Page 3 of 9`。
2. **重复页眉页脚**：位于边缘带、把数字归一成 `#` 之后在多页上重复出现
   （阈值 `max(2, ceil(页数 * 30%))`）。两页文档里出现两次就算重复。
3. 其余一律保留 —— **宁漏删不错删**：页眉多留一句只是检索噪声，
   把正文首行当页眉删掉则是信息丢失，且下游完全无法察觉。

已知局限（写出来是因为它会影响 D6 的引用质量）：

- 只对**有纵向坐标**的格式生效。Word 的 bbox 是流式的（`y0 == y1`），
  页码/页眉本来也不在 body 里（在 sectPr），所以 docx 一律跳过；
  PPT 每页只有一张幻灯片，也没有"页眉"概念。
- 单页文档没有"重复"证据，只剩页码规则。
- 页眉正好超过 120 字符、或者带着正文一起排进同一条视觉块时，删不掉。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import replace

from lab.rag.cleaning.report import DroppedBlock
from lab.rag.types import ParsedDocument, ParsedPage, TextBlock

#: 页面上下各 8% 视为"边缘带"。A4 高度 842pt → 上下各 67pt ≈ 2.4cm，
#: 比常见页边距（2.5cm）略大一点：宁可把紧贴页边的一行也算进候选。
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

    返回新页面而不是原地改：`ParsedPage` / `TextBlock` 是 frozen dataclass，
    D2 的输出可以在多处共享，清洗不能把它改掉。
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

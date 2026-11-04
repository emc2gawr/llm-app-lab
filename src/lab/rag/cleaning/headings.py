"""D3：解析器没给标题层级的文档，用正文形态反推层级。

为什么需要它：

    Word 靠样式（`Heading 1..3`）、PPT 靠标题占位符，层级是**带出来的**，不用猜。
    但 PDF 没有样式 —— 只有字号和加粗，而 PyMuPDF 的块级期望值里没有稳定的"这是标题"信号。
    所以 PDF 里 `第 3 章 检索`、`3.2 向量索引`、`一、总体情况` 这些**形态本身就带层级**的写法，
    只能靠正则认。

    这不是"聪明的启发式"，而是"中文公文/技术文档的排版惯例"。认错的风险由调用方承担：
    清洗层只做"从 0 推断到 1..6"，**不会覆盖解析器已经给出的层级**。

判断顺序（先长后短，先特异后通用）：章 → 附录/附件 → 阿拉伯数字多级编号 → 一、 → （一） → （1）。

反例写死在代码里：`2026 年 5 月` 开头是 4 位数字，`1706.03762 Attention...`（arXiv 编号）
是 4 位一级号，两者都**不能**被当成"第 1 级标题" —— 所以数字编号只认 1~2 位的段。
"""

from __future__ import annotations

import re

#: 超过这个长度基本是正文句，不是标题。
_MAX_HEADING_CHARS = 60

#: 以这些标点结尾的是句子，不是标题。
_SENTENCE_ENDINGS = "。；;！？!?，,"

_CHAPTER_RE = re.compile(r"^第\s*[0-9一二三四五六七八九十百千零〇两]+\s*[章节篇部]\s*")
_APPENDIX_RE = re.compile(r"^(?:附录|附件|附表|附图)\s*[A-Za-z一二三四五六七八九十0-9]")
#: `1`、`1.2`、`3.4.1` 后面必须跟分隔符，避免把 `1.5 亿元` 这种正文数字当成标题。
_NUMBERED_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,2})*)[、.．)）\s]\s*")
#: 数字编号后面紧跟这些字，说明是"数量词"而不是章节号。
_NUMBER_FOLLOWERS = ("年", "月", "日", "元", "亿", "万", "个", "季度", "%")
_CN_ORDERED_RE = re.compile(r"^[一二三四五六七八九十]{1,3}、\s*")
_PAREN_CN_RE = re.compile(r"^[（(][一二三四五六七八九十]{1,3}[)）]\s*")
_PAREN_NUM_RE = re.compile(r"^[（(]\d{1,2}[)）]\s*")

_MAX_LEVEL = 6


def infer_heading_level(text: str) -> int:
    """猜这个块的标题层级；猜不出返回 0（当作正文）。

    返回 1..6，与 `TextBlock.heading_level` 的取值范围一致。
    """
    title = " ".join(text.split())
    if not title or len(title) > _MAX_HEADING_CHARS:
        return 0
    if title[-1] in _SENTENCE_ENDINGS:
        return 0

    if _CHAPTER_RE.match(title):
        return 1
    if _APPENDIX_RE.match(title):
        return 1

    numbered = _NUMBERED_RE.match(title)
    if numbered is not None:
        rest = title[numbered.end() :]
        if rest.startswith(_NUMBER_FOLLOWERS):
            return 0
        # `3.4.1` 有两层点 → 第 3 级。
        return min(_MAX_LEVEL, numbered.group(1).count(".") + 1)

    if _CN_ORDERED_RE.match(title):
        return 2
    if _PAREN_CN_RE.match(title):
        return 3
    if _PAREN_NUM_RE.match(title):
        return 3
    return 0

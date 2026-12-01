"""解析器没给标题层级的文档（PDF），用正文形态反推层级；不覆盖解析器已给的层级。
判断顺序：章 → 附录/附件 → 阿拉伯数字多级编号 → 一、 → （一） → （1）；返回 1..6，认不出返回 0。
数字编号只认 1~2 位段：`2026 年 5 月`、arXiv 的 `1706.03762` 不能被当成一级标题。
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
    """猜这个块的标题层级；猜不出返回 0（当作正文）。"""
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

"""把文本拆成"句子级"的单位，以及在超长句子上做硬切。

为什么先拆句：切片的**语义边界**应该是句子/段落，而不是字符。按字符切会把
"公开市场操作净投放"切成"公开市场操作净" + "投放"，两个切片都检索不到原意。
中文没有空格，句子边界是唯一可靠的语义锚点。

硬切（`hard_split`）只在一种情况下发生：**单句就超过 chunk_size**（表格残行、
没有标点的长公式、OCR 出来的一大段）。这不是理想情况，但比"整篇塞进一个切片"
强，并且 `reasons` 里会记 `hard_split`，便于事后统计有多少内容是被硬切的。
"""

from __future__ import annotations

from collections.abc import Callable

#: 句末标点。分号也算：公文里"；"常用来分隔并列的政策条目，切在这里语义完整。
SENTENCE_END = "。！？；!?;"
#: 句末标点后面可能紧跟的收尾符号，要一起吃进当前句，否则会出现只有引号的碎片。
CLOSERS = "”’」』）)》〉\"'"


def _is_period_end(text: str, index: int) -> bool:
    """ASCII 句号算不算句末。

    英文文档（arXiv 那 5 篇）只按 ". " 断句，但 "." 还出现在小数（"5.2"）、
    缩写（"e.g."）、编号（"3.1"）里。规则：**后面必须跟空白或到结尾**，
    这样 "5.2"、"3.1.4" 不会被切开，而 "First one. Second" 会。
    """
    if text[index] != ".":
        return False
    following = index + 1
    return following >= len(text) or text[following].isspace()


def split_paragraphs(text: str) -> list[str]:
    """按空行拆段。清洗层保证了"段落之间有空行、段内没有空行"这个不变量。"""
    paragraphs: list[str] = []
    for block in text.split("\n\n"):
        stripped = block.strip()
        if stripped:
            paragraphs.append(stripped)
    # 没有空行时整段是 1 个段落；有单换行时按行兜底，避免整篇被当成一段。
    if len(paragraphs) <= 1 and "\n" in text:
        lines = [line.strip() for line in text.split("\n")]
        return [line for line in lines if line]
    return paragraphs


def split_sentences(paragraph: str) -> list[str]:
    """按句末标点拆句，标点和紧随的收尾符号留在句尾。"""
    sentences: list[str] = []
    start = 0
    index = 0
    length = len(paragraph)
    while index < length:
        char = paragraph[index]
        if char in SENTENCE_END or _is_period_end(paragraph, index):
            end = index + 1
            while end < length and paragraph[end] in CLOSERS:
                end += 1
            piece = paragraph[start:end].strip()
            if piece:
                sentences.append(piece)
            start = end
            index = end
            continue
        index += 1
    tail = paragraph[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences


def hard_split(
    text: str,
    *,
    limit: int,
    counter: Callable[[str], int],
) -> list[str]:
    """把超长文本切成若干段，每段 token 数不超过 limit。

    用二分找"最长可行前缀"，因为 `counter` 是估算函数、不是线性的长度关系
    （中英文密度不同），所以不能简单地按 len(text) / n 均分。
    """
    if limit <= 0:
        raise ValueError(f"limit 必须为正数，收到 {limit}")
    text = text.strip()
    if not text:
        return []

    pieces: list[str] = []
    start = 0
    total = len(text)
    while start < total:
        low = start + 1
        high = total
        best = low
        while low <= high:
            middle = (low + high) // 2
            if counter(text[start:middle]) <= limit:
                best = middle
                low = middle + 1
            else:
                high = middle - 1
        piece = text[start:best].strip()
        if piece:
            pieces.append(piece)
        start = best
    return pieces

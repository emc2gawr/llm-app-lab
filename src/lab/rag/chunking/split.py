"""把文本拆成句子级单位，并对超长句子做硬切。

中文没有空格，句子边界是唯一可靠的语义锚点；按字符切会切断词义。
"""

from __future__ import annotations

from collections.abc import Callable

#: 句末标点；分号也算（公文里"；"常用来分隔并列条目）。
SENTENCE_END = "。！？；!?;"
#: 句末标点后可能紧跟的收尾符号，要一起并入当前句，否则会出现只有引号的碎片。
CLOSERS = "”’」』）)》〉\"'"


def _is_period_end(text: str, index: int) -> bool:
    """ASCII 句号算句末的条件：后面必须跟空白或已到结尾。

    否则 "5.2"、"e.g."、"3.1.4" 会被误切开。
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
    """把超长文本切成每段 token 数不超过 limit 的若干段。

    用二分找最长可行前缀：`counter` 是估算函数，与字符长度不成比例，不能按长度均分。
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

"""中文/英文关键词分词：CJK 连续段取 bigram，非 CJK 段取 `[0-9a-z]+` 词。
不做词典分词：bigram 确定性、对未登录词不挑食；代价是索引条目变多（n 个汉字 → n-1 个 token）且丢词序。
`MAX_TOKEN_LEN` 必须与 `lab.db.models.MAX_TERM_LEN`（`chunk_terms.term` 列宽）一致，测试里有断言钉住。
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

# CJK 统一表意文字（含扩展 A 与兼容区）。不含标点：标点不参与匹配。
_CJK_RANGES = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
)

#: 词条长度上限，必须与 `lab.db.models.MAX_TERM_LEN`（`chunk_terms.term` 列宽）一致。
MAX_TOKEN_LEN = 40

# 非 CJK 段里只认字母数字；`GPT-4` 会拆成 `gpt` + `4`，够用且可预期。
_ASCII_TOKEN_RE = re.compile(r"[0-9a-z]+")


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in _CJK_RANGES)


def tokenize(text: str) -> list[str]:
    """把一段文本切成词条列表（保序、可重复）。

    - CJK 连续段：长度 1 取单字，长度 ≥2 取相邻 bigram；
    - 其它字符：只保留 `[0-9a-z]+`（先 NFKC 归一、再 lower）；
    - 空白与标点直接丢弃。
    """
    if not text:
        return []

    normalized = unicodedata.normalize("NFKC", text).lower()

    tokens: list[str] = []
    buffer: list[str] = []
    cjk_run: list[str] = []

    def flush_cjk() -> None:
        if not cjk_run:
            return
        if len(cjk_run) == 1:
            tokens.append(cjk_run[0])
        else:
            for index in range(len(cjk_run) - 1):
                tokens.append(cjk_run[index] + cjk_run[index + 1])
        cjk_run.clear()

    def flush_ascii() -> None:
        if buffer:
            tokens.extend(_ASCII_TOKEN_RE.findall("".join(buffer)))
            buffer.clear()

    for char in normalized:
        if _is_cjk(char):
            flush_ascii()
            cjk_run.append(char)
        elif char.isascii() and char.isalnum() or (char.isascii() and char in "._+-"):
            # 用分隔符把 `state-of-the-art` 里的连字符也当边界，最终由正则再筛
            flush_cjk()
            buffer.append(char)
        else:
            flush_cjk()
            flush_ascii()

    flush_cjk()
    flush_ascii()

    return [token for token in tokens if len(token) <= MAX_TOKEN_LEN]


def term_frequencies(text: str) -> dict[str, int]:
    """词条 → 出现次数。写 `chunk_terms` 表用。"""
    return dict(Counter(tokenize(text)))


def token_count(text: str) -> int:
    """词条总数（BM25 里的文档长度 `dl` 用它，而不是字符数）。"""
    return len(tokenize(text))

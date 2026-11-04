"""中文/英文关键词分词：CJK 用 bigram，拉丁字母/数字用词。

为什么不装 zhparser、不用 jieba，理由都在 `docs/decisions-w5.md` 的 W5-D1：
- `pgvector/pgvector:pg16` 里只有 pg_trgm / unaccent，没有 zhparser、pg_bigm、pgroonga
  （实测 `/usr/share/postgresql/16/extension/`）；自建镜像要编 SCWS + 扩展，
  体积和 CI 构建时间都要涨，而它给的还是 tsvector 的 ts_rank，不是真 BM25。
- bigram 无字典、确定性、对未登录词（人名/机构名/新词）不挑食；
  代价是索引条目变多（n 个汉字 → n-1 个 token）、丢掉词序信息。

对 BM25 来说，"token 是什么"只影响召回集合与 tf，不影响打分公式本身：
把 bigram 当成"词"用，IDF 自然会压低"的了是"这类高频片段。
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

#: 词条长度上限，必须与 `lab.db.models.MAX_TERM_LEN`（`chunk_terms.term` 的列宽）一致；
#: `tests/unit/test_rag_lexical_tokenizer.py` 里有一条断言把这个耦合钉住。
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

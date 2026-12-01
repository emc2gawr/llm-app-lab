"""把视觉行拼回语义段落：行尾连字符合并、两侧都是 ASCII 词才补空格、CJK 直接粘。
PDF 每个视觉行一个换行符，按行切片会切断句子；段落之间的空行保留，切片器靠它分段。
"""

from __future__ import annotations

import re

#: 软连字符（排版用，不可见）。留着会污染 token 统计和向量。
_SOFT_HYPHEN = "\u00ad"

#: 行尾的连字符：ASCII 的 `-` 和 Unicode 的两种。
_HYPHENS = "-\u2010\u2011"

#: 这些字符出现在行首时，不该在它前面加空格。
_NO_SPACE_BEFORE = "），。、；：！？》」』】〕）〕％%…·,.;:!?)]}"

#: 这些字符出现在行尾时，不该在它后面加空格。
_NO_SPACE_AFTER = "（《「『【〔（([{'\"'"

_ASCII_WORD = re.compile(r"[A-Za-z0-9]")

#: 删 C0/C1 控制字符：PostgreSQL 的 text 列不收 NUL，PDF 子集字体与 PPT 还会漏出
#: 0x01/0x0B 等。保留换行与制表符（段落边界 / 表格分隔符）。
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def strip_control_chars(text: str) -> str:
    """删掉 C0/C1 控制字符（保留换行与制表符）。"""
    return _CONTROL_CHARS.sub("", text)


#: 连续两个以上的空格/制表符/全角空格 → 一个半角空格。
_MULTI_SPACE = re.compile(r"[ \t\u3000]{2,}")


def _needs_space(left: str, right: str) -> bool:
    """合并两行时中间要不要补一个空格。"""
    if not left or not right:
        return False
    if right[0] in _NO_SPACE_BEFORE:
        return False
    if left[-1] in _NO_SPACE_AFTER:
        return False
    # 只有两侧都是 ASCII 词字符才补空格：`2026` + `年`、中文句子里都不补。
    return bool(_ASCII_WORD.match(left[-1]) and _ASCII_WORD.match(right[0]))


def merge_hard_wraps(text: str) -> tuple[str, int]:
    """合并块内的硬换行。返回（合并后的文本, 合并次数）。"""
    lines = [line.rstrip() for line in text.replace(_SOFT_HYPHEN, "").split("\n")]
    merged: list[str] = []
    joins = 0
    for line in lines:
        if not line:
            merged.append("")
            continue
        if not merged or not merged[-1]:
            merged.append(line)
            continue
        previous = merged[-1]
        if (
            previous[-1] in _HYPHENS
            and len(previous) >= 2
            and previous[-2].isascii()
            and previous[-2].isalpha()
            and line[0].islower()
        ):
            # 英文断词：`vec-` + `tor` → `vector`，连字符本身丢掉。
            merged[-1] = previous[:-1] + line
            joins += 1
        elif _needs_space(previous, line):
            merged[-1] = f"{previous} {line}"
            joins += 1
        else:
            merged[-1] = previous + line
            joins += 1
    return "\n".join(merged), joins


def normalize_spaces(text: str) -> str:
    """压掉多余空白，并去掉每行首尾空白。"""
    collapsed = _MULTI_SPACE.sub(" ", text.replace("\u3000", " "))
    return "\n".join(line.strip() for line in collapsed.split("\n")).strip()


def clean_paragraph(text: str) -> tuple[str, int]:
    """正文块的清洗：合并硬换行 + 归一空白。返回（文本, 合并次数）。"""
    merged, joins = merge_hard_wraps(text)
    return normalize_spaces(merged), joins

"""把私用区（PUA）符号字体码点归一成可读文本。
已知映射 U+F050→✓、U+F04F→✗（Wingdings 2）；其余无证据的私用区字符直接删掉而不是猜。
放在清洗入口而不是表格转换里：正文块里也会出现 PUA。
"""

from __future__ import annotations

import re

#: 有语义证据的私用区码点 → 可读字符。
_SYMBOL_MAP = {
    "\uf050": "✓",  # Wingdings 2：勾
    "\uf04f": "✗",  # Wingdings 2：叉
}

#: Unicode 私用区（BMP 内 E000–F8FF）：字体符号都落在这段，没有统一语义。
_PRIVATE_USE = re.compile(r"[\ue000-\uf8ff]")


def normalize_symbols(text: str) -> str:
    """把私用区码点换成可读符号；没有映射的私用区字符直接删掉。"""
    if not _PRIVATE_USE.search(text):
        return text
    return _PRIVATE_USE.sub(lambda match: _SYMBOL_MAP.get(match.group(), ""), text)


def has_private_use(text: str) -> bool:
    """文本里有没有私用区字符（给探针脚本和报告统计用）。"""
    return _PRIVATE_USE.search(text) is not None


def count_private_use(text: str) -> int:
    """私用区码点的个数，进 `CleanStats` 报告用。"""
    return len(_PRIVATE_USE.findall(text))

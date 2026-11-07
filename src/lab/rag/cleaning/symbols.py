"""D5 补丁 2/3：把私用区符号字体的码点归一成可读文本。

背景（W6-D5 诊断结论，和最初的假设不一样）：
    t-001 的 badcase 一直被记成「表格勾选符号在 TSV→Markdown 时丢了」。
    实测不是：`_escape_cell` 和 `tsv_to_markdown` 一个字符都没丢。
    真实情况是 PPT 把 ✓/✗ 存成了 **Wingdings 2 的私用区码点** `U+F050` / `U+F04F`，
    于是库里、向量里、喂给模型的提示词里，那个格子都是 `\\uf050` ——
    对人和模型都是不可解字符，效果等同于丢失。

    XML 证据：`<a:sym typeface="Wingdings 2" panose="05020102010507070707" .../>`。
    python-pptx 的 `run.font.name` 只读 `a:latin`，所以它返回 None/Calibri，
    这也是为什么"看字体名"这条路走不通。

映射表只收**有证据**的条目：
    U+F050 → ✓   U+F04F → ✗
    证据不是查 Wingdings 对照表，而是这张表自己的语义 ——
    `Persistent identification` 三列全 ✓；`Conditions under which they are invoked`、
    `Multi-source agreement` 只有最后一列（aFDO）是 ✓，另两列 ✗。
    这与 d1 里 t-001 的答案要点「仅有 aFDO 一列被标记」独立吻合。

    其余私用区字符（p14 的两个 Wingdings 装饰符 `U+F08C`/`U+F08D`）没有语义证据，
    **直接删掉**而不是猜：它们的邻居正文已经写明 `VAR123 == VAR 123` / `Benign != Pathogenic`，
    符号本身是冗余装饰，留着反而污染 token。

为什么不放进 `tsv_to_markdown`：PUA 不只在表格里（p14 是正文 text 块），
而且表格转换是"排版"职责，码点归一是"字符"职责 —— 放在清洗入口对两种块都生效。
"""

from __future__ import annotations

import re

#: 有语义证据的私用区码点 → 可读字符。
_SYMBOL_MAP = {
    "\uf050": "✓",  # Wingdings 2：勾
    "\uf04f": "✗",  # Wingdings 2：叉
}

#: Unicode 私用区（BMP 内 E000–F8FF）。这一段没有统一语义，只能靠映射表或丢弃。
_PRIVATE_USE = re.compile(r"[\ue000-\uf8ff]")


def normalize_symbols(text: str) -> str:
    """把私用区码点换成可读符号；没有映射的私用区字符直接删掉。

    只处理 BMP 私用区：字体符号（Wingdings/Webdings/Symbol）都落在这段。
    返回新字符串，不改原对象 —— 调用方（pipeline）已经是"取返回值"的写法。
    """
    if not _PRIVATE_USE.search(text):
        return text
    return _PRIVATE_USE.sub(lambda match: _SYMBOL_MAP.get(match.group(), ""), text)


def has_private_use(text: str) -> bool:
    """文本里有没有私用区字符（给探针脚本和报告统计用）。"""
    return _PRIVATE_USE.search(text) is not None


def count_private_use(text: str) -> int:
    """私用区码点的个数，进 `CleanStats` 报告用。"""
    return len(_PRIVATE_USE.findall(text))

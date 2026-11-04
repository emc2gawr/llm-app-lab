"""D3：把"视觉行"拼回"语义段落"。

PDF 抽取出来的是视觉行：段落里每换一行就有一个 `\\n`，
`get_text("dict")` 给的块其实是"视觉上的一段"，一段 200 字的中文会拆成 6 行。
如果直接按行切片，一个句子会被切成两三片，检索时哪片都不完整 —— 这是 RAG 最典型的
"切碎"事故，而且从检索结果上看起来像"模型没理解"，很难定位。

三条规则：

1. **行尾连字符**：`vec-\\ntor` → `vector`（英文断词跨行）。
2. **两侧都是 ASCII 词字符** → 用一个空格连接（英文句子）。
3. **至少一侧是 CJK/标点** → 直接粘（中文不空格；且 `。`/`，` 前不能有空格）。

段落之间用空行分隔，空行保留 —— 靠空行判断"这是另一段"是 D4 做语义切片的输入之一。

代价：这一步会**丢掉原来每一行的位置**（行级 bbox 在 D2 已经聚合到块级），
所以"引用精确到行"做不到，W4 的粒度是"块 + 页码"。这也是 D1 里 `chunks.page` 只到页的原因。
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

#: 连续两个以上的空格/制表符/全角空格 → 一个半角空格。
#: PostgreSQL 的 text 列不允许 NUL（0x00）；PDF 子集字体还会漏出 0x01/0x13/0x17，
#: PPT 里出现过竖制表符 0x0B。肉眼不可见，但会让 INSERT 直接失败。
#: 保留 `\n`(0x0A) 与 `\t`(0x09)：换行是段落边界，制表符是表格分隔符，都有语义。
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def strip_control_chars(text: str) -> str:
    """删掉 C0/C1 控制字符（保留换行与制表符）。

    为什么放在清洗入口而不是入库前：D5 只负责"搬运"，脏字符是 D2/D3 的问题；
    而且切片文本和 `content_hash` 都基于清洗后的结果，越早剥掉越一致。
    """
    return _CONTROL_CHARS.sub("", text)


_MULTI_SPACE = re.compile(r"[ \t\u3000]{2,}")


def _needs_space(left: str, right: str) -> bool:
    """合并两行时中间要不要补一个空格。"""
    if not left or not right:
        return False
    if right[0] in _NO_SPACE_BEFORE:
        return False
    if left[-1] in _NO_SPACE_AFTER:
        return False
    # 只有"两侧都是 ASCII 词字符"才补空格：英文句子需要，中文不需要，
    # `2026` + `年` 也不需要（中文里数字和量词连着写）。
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
    """压掉多余空白，并去掉每行首尾空白。

    代价：PPT 备注里的缩进（`    • 第二点`）会被拍平。W4 不靠缩进表达结构，
    结构信息在 `block_kind` 和标题层级里，所以这个代价可以接受。
    """
    collapsed = _MULTI_SPACE.sub(" ", text.replace("\u3000", " "))
    return "\n".join(line.strip() for line in collapsed.split("\n")).strip()


def clean_paragraph(text: str) -> tuple[str, int]:
    """正文块的清洗：合并硬换行 + 归一空白。返回（文本, 合并次数）。"""
    merged, joins = merge_hard_wraps(text)
    return normalize_spaces(merged), joins

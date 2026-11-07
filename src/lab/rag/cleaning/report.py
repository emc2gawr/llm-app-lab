"""D3 清洗的结果记录：删了什么、合并了多少、字符数怎么变的。

为什么单独一层，而不是让 `clean_document` 只返回一个干净的 `ParsedDocument`：

    清洗效果要写成数字（"删掉 37 个页眉页脚块、合并 214 处硬换行、字符 -6.8%"），
    这些数字最终会进报告和 README。如果只返回文档，想再拿这些数字就得把清洗重跑一遍，
    而且"删对了没有"也没法抽查。

    `DroppedBlock` 保留被删块的原文（截断到 80 字符）和原因，
    是为了让"误删正文"这种事一眼能看出来 —— 去页眉是启发式，一定会误删。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lab.rag.types import ParsedDocument


@dataclass(frozen=True, slots=True)
class DroppedBlock:
    """被删掉的一个块。保留原因和原文片段，方便人工抽查。"""

    page_number: int
    block_number: int
    text: str
    reason: str


@dataclass(frozen=True, slots=True)
class CleanStats:
    """一次清洗的计数。全部是"能写进报告"的整数，没有浮点。"""

    chars_before: int
    """清洗前的正文字符数（`ParsedDocument.text_length`）。"""

    chars_after: int
    """清洗后的正文字符数。"""

    dropped_blocks: int = 0
    """删掉的块数（页眉、页脚、页码，以及清洗后为空的块）。"""

    merged_lines: int = 0
    """合并掉的硬换行数（PDF 每个视觉行都是一个换行，一次合并减一行）。"""

    tables_converted: int = 0
    """从 TSV 拍平文本转成 Markdown 的表格数。"""

    headings_inferred: int = 0
    """解析器没给层级、由正则推断出层级的小标题数。"""

    symbols_normalized: int = 0
    """归一成可读字符的私用区码点数（Wingdings 勾叉等）。"""

    @property
    def chars_removed(self) -> int:
        return self.chars_before - self.chars_after

    @property
    def removed_ratio(self) -> float:
        """字符数下降比例。清洗前为空时返回 0，避免除零。"""
        if self.chars_before <= 0:
            return 0.0
        return self.chars_removed / self.chars_before

    def as_dict(self) -> dict[str, int]:
        """给 `clean_report.py` 和日志用；顺序固定，方便 diff。"""
        return {
            "chars_before": self.chars_before,
            "chars_after": self.chars_after,
            "chars_removed": self.chars_removed,
            "dropped_blocks": self.dropped_blocks,
            "merged_lines": self.merged_lines,
            "tables_converted": self.tables_converted,
            "headings_inferred": self.headings_inferred,
            "symbols_normalized": self.symbols_normalized,
        }


@dataclass(frozen=True, slots=True)
class CleanResult:
    """清洗的完整结果：干净文档 + 数字 + 被删清单。"""

    document: ParsedDocument
    stats: CleanStats
    dropped: tuple[DroppedBlock, ...] = field(default_factory=tuple)

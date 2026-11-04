"""D3：清洗与结构化 —— 把"解析出来的字"变成"能喂给切片器的段落"。

D2 的产物是"忠实但粗糙"的：页眉页脚都在、PDF 每个视觉行一个 `\\n`、表格被拍平成带 `\\t`
的文本、PDF 没有标题层级。这一层只做四件事（顺序见 `pipeline.py`）：

    layout    页眉/页脚/页码   ← 靠 bbox + 跨页重复
    tables    TSV → Markdown   ← 让检索与展示都看得懂行列
    text      合并硬换行       ← 把"视觉行"拼回"语义段落"
    headings  层级推断         ← 只给"解析器没给层级"的格式兜底（PDF）

边界（这一层**不做**什么）：

- 不切片：切片的 token 预算、重叠、标题驱动都在 D4。
- 不改页码、不删页：页码是 D1 的 NOT NULL 约束，删页会让后续页码错位。
- 不判断"这段有没有用"：相关性是检索阶段的事，清洗阶段删内容＝不可逆的信息丢失。

模块结构（每个文件一个决策，方便单独测）：

    report.py     DroppedBlock / CleanStats / CleanResult
    layout.py     去页眉页脚页码
    text.py       合并硬换行、压空白
    tables.py     TSV → Markdown
    headings.py   层级正则推断
    pipeline.py   `clean_document` 编排
"""

from __future__ import annotations

from lab.rag.cleaning.pipeline import clean_document
from lab.rag.cleaning.report import CleanResult, CleanStats, DroppedBlock

__all__ = ["CleanResult", "CleanStats", "DroppedBlock", "clean_document"]

"""清洗层：把解析出来的字变成能喂给切片器的段落。
顺序：layout（页眉页脚页码）→ tables（TSV→Markdown）→ text（合并硬换行）→ headings（层级推断）。
边界：不切片、不改页码不删页、不判断内容相关性。
"""

from __future__ import annotations

from lab.rag.cleaning.pipeline import clean_document
from lab.rag.cleaning.report import CleanResult, CleanStats, DroppedBlock

__all__ = ["CleanResult", "CleanStats", "DroppedBlock", "clean_document"]

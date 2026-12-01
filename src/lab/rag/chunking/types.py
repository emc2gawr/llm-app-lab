"""切片的输出形状。

`ChunkDraft` 字段与 `lab.db.models.Chunk` 的列一一对应，额外三项走 `meta` JSONB。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from lab.rag.types import BlockKind


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    """一个待入库的切片。"""

    #: 文档内序号，从 0 开始不跳号（与 doc_id 一起做幂等 upsert）。
    chunk_index: int
    #: 切片起点页码（1-based）。**NOT NULL**：必须能溯源到页码。
    page: int
    #: 切片终点所在页码。跨页切片 `page_end > page`。
    page_end: int
    #: text / table / notes。表格与备注块独立成切片，不和正文混。
    kind: BlockKind
    #: 标题路径，例如 "第三章 货币政策 > 3.1 公开市场操作"。第一层标题前为 None。
    section: str | None
    content: str
    token_count: int
    #: content 的 sha256，用于"同一份文档重复导入"的去重。
    content_hash: str
    #: 标题路径的结构化形式。
    heading_path: tuple[str, ...] = ()
    #: 组成这个切片的块编号，用于溯源。
    block_numbers: tuple[int, ...] = ()
    #: 超过 chunk_size 但按规则不切的块（长表格）。D5 记日志、D6 里标红。
    oversized: bool = False
    #: 切分原因（heading / size / table / notes / hard_split）。
    reasons: tuple[str, ...] = field(default_factory=tuple)

    def to_meta(self) -> dict[str, Any]:
        """转成 `chunks.meta` 的 JSONB 内容，只放可序列化的字段。"""
        return {
            "page_end": self.page_end,
            "heading_path": list(self.heading_path),
            "block_numbers": list(self.block_numbers),
            "oversized": self.oversized,
            "reasons": list(self.reasons),
        }


def content_hash(text: str) -> str:
    """切片内容的稳定指纹（换行/空白已由清洗层归一，所以 hash 可比）。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

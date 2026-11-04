"""切片的输出形状。

`ChunkDraft` 是"还没入库的切片"：字段名和 `lab.db.models.Chunk` 的列一一对应，
多出来的两个（`heading_path` / `block_numbers` / `oversized`）走 `meta` JSONB。
这么做的好处是 D5 的入库层不需要做任何字段翻译 —— 它只负责算向量和写库。

为什么不在切片阶段直接返回 ORM 对象：切片是纯函数，输入 `ParsedDocument`、
输出不可变数据，才能在测试里 400 token / 60 overlap 这种参数上反复跑而不碰数据库。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from lab.rag.types import BlockKind


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    """一个待入库的切片。"""

    #: 文档内序号，从 0 开始，连续不跳号（D5 靠它 + doc_id 做幂等 upsert）。
    chunk_index: int
    #: 切片起点所在页码（1-based）。**NOT NULL** —— 课程要求"能溯源到页码"。
    page: int
    #: 切片终点所在页码。跨页切片 `page_end > page`。
    page_end: int
    #: text / table / notes。表格与备注块独立成切片，不和正文混。
    kind: BlockKind
    #: 标题路径，例如 "第三章 货币政策 > 3.1 公开市场操作"。第一层标题前为 None。
    section: str | None
    content: str
    token_count: int
    #: content 的 sha256，D5 用它做"同一份文档重复导入"的去重。
    content_hash: str
    #: 标题路径的结构化形式（D6 调试页要按层级展开）。
    heading_path: tuple[str, ...] = ()
    #: 组成这个切片的块编号，排查"这段话是从哪来的"时用。
    block_numbers: tuple[int, ...] = ()
    #: 超过 chunk_size 但按规则不切的块（长表格）。D5 记日志、D6 里标红。
    oversized: bool = False
    #: 预留：切分原因（heading / size / table / notes / hard_split），便于统计。
    reasons: tuple[str, ...] = field(default_factory=tuple)

    def to_meta(self) -> dict[str, Any]:
        """转成 `chunks.meta` 的 JSONB 内容。只放能 JSON 序列化的东西。"""
        return {
            "page_end": self.page_end,
            "heading_path": list(self.heading_path),
            "block_numbers": list(self.block_numbers),
            "oversized": self.oversized,
            "reasons": list(self.reasons),
        }


def content_hash(text: str) -> str:
    """切片内容的稳定指纹（换行/空白已经由清洗层归一，所以 hash 可比）。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

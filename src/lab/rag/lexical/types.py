"""关键词检索的返回结构。

和向量检索的 `SearchHit` 分开：那边的"距离"是可比的绝对量（余弦），
这边的 `score` 是 BM25 分的加和，**只在本请求内可比**——两种分数量纲不同，
混在一个 dataclass 里迟早有人拿 `distance < 0.5` 去筛 BM25 结果。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LexicalHit:
    """一条关键词命中。字段与 `SearchHit` 对齐，方便上层做 RRF 合并。"""

    chunk_id: int
    document_id: uuid.UUID
    filename: str
    doc_type: str
    page: int
    section: str | None
    kind: str
    content: str
    score: float
    rank: int

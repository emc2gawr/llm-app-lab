"""关键词检索的返回结构。
`score` 是 BM25 分的加和，只在本请求内可比；与向量召回的余弦距离量纲不同，不要混用。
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
    #: 切片在文档里的序号，用于把同一处的相邻切片排在相邻位置。
    chunk_index: int = 0

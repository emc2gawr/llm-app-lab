"""In-memory cache for vectors keyed by space and content hash."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from lab.rag.embedding.base import EmbeddingIdentity


def cache_key(space: EmbeddingIdentity, content_hash: str) -> str:
    """Namespace a content hash by vector space."""
    return json.dumps((space["provider"], space["model"], space["dim"], content_hash))


@runtime_checkable
class EmbeddingCache(Protocol):
    """按内容哈希取/存向量。"""

    def get(self, content_hash: str) -> tuple[float, ...] | None: ...

    def put(self, content_hash: str, vector: Sequence[float]) -> None: ...


@dataclass(slots=True)
class MemoryEmbeddingCache:
    """最朴素的字典缓存，带命中统计（报告的"复用了多少个"就来自这里）。"""

    hits: int = 0
    misses: int = 0
    _values: dict[str, tuple[float, ...]] = field(default_factory=dict)

    def get(self, content_hash: str) -> tuple[float, ...] | None:
        vector = self._values.get(content_hash)
        if vector is None:
            self.misses += 1
            return None
        self.hits += 1
        return vector

    def put(self, content_hash: str, vector: Sequence[float]) -> None:
        # 存成 tuple：调用方拿到后改不掉，避免缓存里的向量被改分量。
        self._values[content_hash] = tuple(float(value) for value in vector)

    def __len__(self) -> int:
        return len(self._values)

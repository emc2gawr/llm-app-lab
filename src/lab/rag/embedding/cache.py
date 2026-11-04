"""进程内去重缓存：按 `chunks.content_hash` 记住已经算过的向量。

为什么需要它：真实语料里**同一段文字会重复出现**——页面页脚、模板化的免责声明、
PPT 里重复的"谢谢"、表格里重复的"合计"。一次全量索引里，重复切片往往占 5%~15%；
每次重复都调一次 API，既费钱又变慢。

为什么还留一个"库里的向量"作为第二层：那是**跨次运行**的缓存。同一份文档改了一页、
重跑索引时，没变的切片可以直接复用上次的向量，只对变化的部分付费。第二层在
`indexing.py` 里查（`chunks.content_hash` + `embedding IS NOT NULL`），因为它是 SQL。

为什么不做成 Redis：Redis 里存 1024 维 float 要自己序列化，且 TTL/淘汰策略会和
"向量永久有效"这个语义打架。数据库里的 `chunks.embedding` 本身就是最好的缓存 ——
它就是要被查的东西。这里的进程内字典只是省掉"同一轮里的重复文本"。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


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
        # 存成 tuple：调用方拿到后不可能被意外改掉，避免"缓存里的向量被改了一个分量"这种诡异 bug。
        self._values[content_hash] = tuple(float(value) for value in vector)

    def __len__(self) -> int:
        return len(self._values)

"""embedding 的协议与结果结构。

为什么用 `Protocol` 而不是抽象基类：索引流程只需要"能把一批文本变成一批向量"这一个
能力，继承一个基类会把测试替身也绑到继承树上。协议是结构化类型，`HashEmbedder`、
`DashScopeEmbedder`、以及测试里的随手类都能直接满足，不需要 import 任何东西。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@runtime_checkable
class Embedder(Protocol):
    """把一个批次的文本变成同序的向量列表。

    约定（三个实现都必须满足，索引流程依赖它们）：

    1. **顺序对齐**：`vectors[i]` 对应 `texts[i]`，长度相等；
    2. **维度一致**：每个向量长度等于 `dim`，等于 `lab.db.models.EMBEDDING_DIM`；
    3. **`api_calls` 是累计计数**：索引报告里的"调用了几次 API"直接读它，
       不要用"文本数 / 批大小"去推算（重试会让两者不一致）。
    """

    @property
    def dim(self) -> int:
        """向量维度。"""
        ...

    @property
    def api_calls(self) -> int:
        """累计发出的请求数（含重试）。"""
        ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """返回与 `texts` 同序的向量；`texts` 为空时返回空列表且不发请求。"""
        ...


@dataclass(frozen=True, slots=True)
class EmbedBatchResult:
    """一次 `embed()` 的观测结果（给报告用，不进数据库）。"""

    vectors: tuple[tuple[float, ...], ...]
    api_calls: int
    texts: int

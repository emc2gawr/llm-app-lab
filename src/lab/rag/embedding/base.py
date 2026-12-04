"""embedding 的协议与结果结构。
用 `Protocol` 而不是抽象基类：索引流程只需要"一批文本 → 一批向量"，实现与测试替身都不必继承。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, TypedDict, runtime_checkable


@runtime_checkable
class Embedder(Protocol):
    """把一个批次的文本变成同序的向量列表。

    约定（索引流程依赖）：`vectors[i]` 对应 `texts[i]`；每个向量长度等于 `dim`，也等于
    `lab.db.models.EMBEDDING_DIM`；`api_calls` 是含重试的累计计数，不能用"文本数 / 批大小"推算。
    """

    @property
    def dim(self) -> int:
        """向量维度。"""
        ...

    @property
    def model(self) -> str:
        """真正被调用的模型名。

        接口回显必须读这里，不能读 `Settings`：`EMBEDDING_PROVIDER=local` 时真正干活的是
        `local_embedding_model`，而 `embedding_model` 仍是 DashScope 的默认值。
        """
        ...

    @property
    def provider(self) -> str:
        """来源：`api` / `local` / `hash`。

        只能来自对象本身：`make_embedder(settings, kind=...)` 可以绕过配置。
        """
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


class EmbeddingIdentity(TypedDict):
    """Persisted identity of a vector space."""

    provider: str
    model: str
    dim: int


def embedding_meta(embedder: Embedder) -> EmbeddingIdentity:
    """Describe the vector space reported by the active embedder."""
    return {"provider": embedder.provider, "model": embedder.model, "dim": embedder.dim}

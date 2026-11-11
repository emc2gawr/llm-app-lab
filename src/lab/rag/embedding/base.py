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
    def model(self) -> str:
        """真正被调用的模型名。

        接口回显必须读这个属性，不能读 `Settings` 里那个"看起来像默认值"的字段：
        `EMBEDDING_PROVIDER=local` 时真正干活的是 `local_embedding_model`，
        而 `embedding_model` 仍然是 DashScope 的默认值 —— 照着配置回显的话，
        界面会长期显示一个从来没被调用过的模型名。
        """
        ...

    @property
    def provider(self) -> str:
        """这个 embedder 的来源：`api` / `local` / `hash`。

        同样只能来自对象本身：调用方可以显式传 `make_embedder(settings, kind="hash")`
        绕过配置，此时 `settings.embedding_provider` 是错的。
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

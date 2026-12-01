"""离线确定性 embedder：把文本哈希成单位向量。
同样的文本永远得到同样的向量，所以只能验证入库/检索链路与幂等性；它不是语义向量，不能评估检索质量（不同文本几乎正交）。
放在 `src/` 而不是测试目录：没有 `EMBEDDING_API_KEY` 时，这是唯一能跑通"入库 + 检索"的实现。
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence

_BYTE_RANGE = 255.0


class HashEmbedder:
    """sha256 → 单位向量。`dim` 个分量由无限延伸的摘要流截取得到。"""

    def __init__(self, *, dim: int) -> None:
        if dim <= 0:
            raise ValueError(f"dim 必须为正数，收到 {dim}")
        self._dim = dim
        self._api_calls = 0

    @property
    def dim(self) -> int:
        return self._dim

    @property
    def model(self) -> str:
        """协议要求回显模型名；带上维度才能区分 4 维测试与 1024 维真表。"""
        return f"hash-{self._dim}"

    @property
    def provider(self) -> str:
        return "hash"

    @property
    def api_calls(self) -> int:
        """永远 0：这个实现不发请求。保留属性是为了满足 `Embedder` 协议。"""
        return self._api_calls

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def _vector(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        values: list[float] = []
        while len(values) < self._dim:
            digest = hashlib.sha256(digest).digest()
            # 每个字节映射到 [-1, 1]，足够散、且不需要随机数种子。
            values.extend(byte / _BYTE_RANGE * 2.0 - 1.0 for byte in digest)
        vector = values[: self._dim]
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0.0:  # 理论上不可能（全零概率 2^-8dim），但除零必须挡住
            vector[0] = 1.0
            return vector
        return [value / norm for value in vector]

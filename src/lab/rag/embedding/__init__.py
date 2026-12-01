"""embedding 与入库。
`Embedder` 协议 + `DashScopeEmbedder`（通义 text-embedding-v3，OpenAI 兼容接口）与
`HashEmbedder`（离线确定性，没有 key 时跑通入库/检索链路）；`MemoryEmbeddingCache` 是进程内去重。
"""

from __future__ import annotations

from lab.rag.embedding.base import Embedder
from lab.rag.embedding.cache import MemoryEmbeddingCache
from lab.rag.embedding.dashscope import DashScopeEmbedder
from lab.rag.embedding.hash import HashEmbedder

__all__ = [
    "DashScopeEmbedder",
    "Embedder",
    "HashEmbedder",
    "MemoryEmbeddingCache",
]

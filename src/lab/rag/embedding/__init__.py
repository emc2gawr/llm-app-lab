"""W4-D5：embedding 与入库。

对外只暴露四样东西：

- `Embedder`：协议（`dim` / `api_calls` / `embed`），业务代码只依赖它；
- `DashScopeEmbedder`：真实实现（通义 `text-embedding-v3`，OpenAI 兼容接口）；
- `HashEmbedder`：**离线确定性**实现，只用来在没有 key 时跑通"入库 + 检索"链路；
- `MemoryEmbeddingCache`：进程内去重缓存。

分成协议 + 两个实现，是为了让"没有 EMBEDDING_API_KEY"这件事变成**可测的分支**，
而不是让测试去 mock 一个 HTTP 客户端。`index_document()` 只认协议，换本地 bge-m3
（未来）时实现一遍协议即可，不需要改索引流程。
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

"""W5-D3：重排（rerank）子包。

现在只有 DashScope `qwen3-rerank` 一个实现。接入点在 M3（初召回 20 → 重排 →
取 3~5），调用方负责"重排失败就降级用原顺序"。
"""

from lab.rag.rerank.client import (
    DEFAULT_MODEL,
    MAX_CANDIDATES,
    MAX_DOCUMENT_TOKENS,
    RerankClient,
    rerank_url,
    usage_tokens,
)
from lab.rag.rerank.pipeline import (
    DEFAULT_CANDIDATES,
    MIN_CANDIDATES,
    RerankOutcome,
    rerank_hits,
)

__all__ = [
    "DEFAULT_CANDIDATES",
    "DEFAULT_MODEL",
    "MAX_CANDIDATES",
    "MAX_DOCUMENT_TOKENS",
    "MIN_CANDIDATES",
    "RerankClient",
    "RerankOutcome",
    "rerank_hits",
    "rerank_url",
    "usage_tokens",
]

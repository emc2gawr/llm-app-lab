"""重排（rerank）子包：DashScope `qwen3-rerank` 与 LM Studio 本地两套实现。

调用方负责降级：`pipeline.rerank_hits` 把超时/未配 key/异常收成 `applied=False` + `reason`。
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

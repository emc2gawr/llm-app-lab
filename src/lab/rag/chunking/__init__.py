"""切片层：把清洗后的 `ParsedDocument` 切成待入库的 `ChunkDraft`。

`chunk_document` 是纯函数（不碰数据库、不读环境变量，缺省值才读），便于按参数反复实验。
"""

from lab.rag.chunking.splitter import chunk_document
from lab.rag.chunking.tokens import TokenCounter, estimate_tokens, heuristic_counter
from lab.rag.chunking.types import ChunkDraft, content_hash

__all__ = [
    "ChunkDraft",
    "TokenCounter",
    "chunk_document",
    "content_hash",
    "estimate_tokens",
    "heuristic_counter",
]

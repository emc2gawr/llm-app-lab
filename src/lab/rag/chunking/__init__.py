"""切片层（W4-D4）：把清洗后的 `ParsedDocument` 变成待入库的 `ChunkDraft`。

为什么单独一层：解析/清洗都只关心"文本是什么"，切片才第一次关心"检索时以什么
为单位"。这一步的参数（`chunk_size=400` / `chunk_overlap=60`）在 W6 会被拿去做
24 组实验，所以它必须是**可以带着参数反复调用的纯函数**：输入文档、输出不可变
数据、不碰数据库、不读环境变量（缺省值才读）。

对外只有三样东西：
- `chunk_document(document, ...)`：主入口；
- `ChunkDraft`：输出形状（字段与 `chunks` 表一一对应）；
- `estimate_tokens` / `TokenCounter`：token 估算（换真 tokenizer 时的接口）。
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

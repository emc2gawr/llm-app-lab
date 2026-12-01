"""关键词检索：分词、词频落库、BM25 打分与查询。
与向量检索是两种召回源（这里怕分词错位，那里怕语义漂移）；两边命中字段对齐（chunk_id/document_id/...），
供上层 RRF 合并。
"""

from __future__ import annotations

from lab.rag.lexical.bm25 import BM25Params, bm25_score, bm25_search, inverse_document_frequency
from lab.rag.lexical.index import store_terms, term_rows
from lab.rag.lexical.tokenizer import MAX_TOKEN_LEN, term_frequencies, token_count, tokenize
from lab.rag.lexical.types import LexicalHit

__all__ = [
    "MAX_TOKEN_LEN",
    "BM25Params",
    "LexicalHit",
    "bm25_score",
    "bm25_search",
    "inverse_document_frequency",
    "store_terms",
    "term_frequencies",
    "term_rows",
    "token_count",
    "tokenize",
]

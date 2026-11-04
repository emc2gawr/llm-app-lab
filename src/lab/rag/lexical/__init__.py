"""关键词检索（W5-M1）：分词、词频落库、BM25 打分与查询。

为什么这一层独立成包而不是塞进 `rag/search.py`：
- 向量检索与关键词检索是**两种召回源**，语义不同、故障模式不同
  （前者怕"语义漂移"，后者怕"分词错位"），放在一起会互相污染返回值约定；
- M2 的 RRF 要把两边的结果按 `chunk_id` 合并，两边都输出"带溯源信息的命中"，
  字段对齐（`chunk_id/document_id/filename/page/section/kind/content`）就能合并；
- 单测可以只测分词与打分公式，不需要数据库。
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

"""W4-D6：RAG 路由的依赖注入。

四个可替换依赖，测试全靠 `app.dependency_overrides` 换掉，不需要真数据库、真网络：

- `get_rag_session`：异步会话（**不 commit**，事务边界在端点里，见 D15）；
- `get_embedder`：按 `Settings.embedding_provider` 造 embedder（默认 `api`，
  离线环境设 `EMBEDDING_PROVIDER=hash` 就能跑通整条链路）；
- `get_indexer` / `get_searcher`：把"落库"和"检索"包成**可替身的可调用对象**。

为什么不像 `main.py` 那样直接 import `index_document` / `search_chunks` 进端点：
那样测试必须造一个假 `AsyncSession`（`execute()` 得返回 SQLAlchemy 的 `Row`，
造得像的成本比被测代码还高），而现在只要替换这两个可调用对象，就能在不连库的
前提下把 HTTP 契约（状态码、字段、错误映射）验完。真库链路由 `scripts/api_smoke.sh`
覆盖 —— 单测和冒烟各管一段，别让单测假装自己是集成测试。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Protocol

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from lab.api.deps import get_client
from lab.core.config import get_settings
from lab.db.session import get_session
from lab.rag.conversation import DialogueTurn, load_recent, save_turn
from lab.rag.embedding import Embedder
from lab.rag.embedding.dashscope import make_embedder
from lab.rag.hybrid import DEFAULT_RRF_K, HybridHit, hybrid_search
from lab.rag.indexing import IndexStats, index_document
from lab.rag.lexical import BM25Params
from lab.rag.rerank.pipeline import RerankOutcome, rerank_hits
from lab.rag.rewrite import RewriteOutcome, rewrite_question
from lab.rag.search import SearchHit, search_chunks
from lab.rag_settings import effective_settings


class Indexer(Protocol):
    """把一个已经落盘的文件索引进库。"""

    async def __call__(
        self,
        session: AsyncSession,
        path: Path,
        *,
        embedder: Embedder,
    ) -> IndexStats: ...


class Searcher(Protocol):
    """按查询向量取最近邻切片。"""

    async def __call__(
        self,
        session: AsyncSession,
        vector: Sequence[float],
        *,
        top_k: int,
    ) -> list[SearchHit]: ...


class HybridSearcher(Protocol):
    """按"向量 + 原文"两路召回并融合（`vector` / `bm25` / `hybrid`）。"""

    async def __call__(
        self,
        session: AsyncSession,
        vector: Sequence[float],
        text: str,
        *,
        top_k: int,
        mode: str,
        rrf_k: int = DEFAULT_RRF_K,
        candidates: int | None = None,
        params: BM25Params | None = None,
    ) -> list[HybridHit]: ...


class Reranker(Protocol):
    """对粗排命中做精排；失败时降级成原顺序（不抛异常）。"""

    async def __call__(
        self,
        query: str,
        hits: Sequence[Any],
        *,
        top_n: int,
    ) -> RerankOutcome[Any]: ...


async def get_rag_session() -> AsyncIterator[AsyncSession]:
    """复用 `lab.db.session.get_session`：**只 yield，不 commit**。"""
    async for session in get_session():
        yield session


@lru_cache(maxsize=1)
def get_embedder() -> Embedder:
    """进程级单例：embedder 内有 httpx 连接池，别每个请求造一个。

    构造时用 `effective_settings()`（`.env` + `data/rag.json` 的覆盖）而不是
    `get_settings()`：设置页里选了模型，下一个请求就该用上。

    **代价**：`lru_cache` 不会自己知道文件变了。所以每个写 `data/rag.json` 的
    端点写完必须 `get_embedder.cache_clear()` —— 先例是 `provider_routes` 里
    写 provider 之后清 `get_client` 的缓存，不清就是「界面里改了模型，检索还是
    用旧模型」，而且不报错，只能重启进程。rerank 那边不需要：`_make_client`
    每次调用都新建客户端（没有连接池可复用）。
    """
    return make_embedder(effective_settings())


async def index_path(
    session: AsyncSession,
    path: Path,
    *,
    embedder: Embedder,
) -> IndexStats:
    """真实索引实现：解析 → 清洗 → 切片 → 向量化 → 写库（只 flush）。"""
    return await index_document(session, path, embedder=embedder)


async def search_by_vector(
    session: AsyncSession,
    vector: Sequence[float],
    *,
    top_k: int,
) -> list[SearchHit]:
    """真实检索实现：`embedding <=> :vector` 排序 + join 文档信息。"""
    return await search_chunks(session, vector, top_k=top_k)


async def search_hybrid(
    session: AsyncSession,
    vector: Sequence[float],
    text: str,
    *,
    top_k: int,
    mode: str,
    rrf_k: int = DEFAULT_RRF_K,
    candidates: int | None = None,
    params: BM25Params | None = None,
) -> list[HybridHit]:
    """真实混合检索：两路各召回一个候选池，RRF 融合后取前 `top_k`。"""
    return await hybrid_search(
        session,
        vector,
        text,
        top_k=top_k,
        mode=mode,
        rrf_k=rrf_k,
        candidates=candidates,
        params=params,
    )


async def rerank_candidates(
    query: str,
    hits: Sequence[Any],
    *,
    top_n: int,
) -> RerankOutcome[Any]:
    """真实精排：`qwen3-rerank`；没配 key 或服务失败时自动降级。"""
    return await rerank_hits(query, hits, top_n=top_n)


def get_indexer() -> Indexer:
    return index_path


def get_searcher() -> Searcher:
    return search_by_vector


def get_hybrid_searcher() -> HybridSearcher:
    return search_hybrid


def get_reranker() -> Reranker:
    return rerank_candidates


SessionDep = Annotated[AsyncSession, Depends(get_rag_session)]
EmbedderDep = Annotated[Embedder, Depends(get_embedder)]
IndexerDep = Annotated[Indexer, Depends(get_indexer)]
SearcherDep = Annotated[Searcher, Depends(get_searcher)]
HybridSearcherDep = Annotated[HybridSearcher, Depends(get_hybrid_searcher)]
RerankerDep = Annotated[Reranker, Depends(get_reranker)]


class HistoryLoader(Protocol):
    """读某个会话最近几轮。"""

    async def __call__(
        self, session: AsyncSession, session_id: str, *, limit: int
    ) -> list[DialogueTurn]: ...


class TurnWriter(Protocol):
    """写一轮问答，返回它的 `turn_index`（只 flush，不 commit）。"""

    async def __call__(
        self,
        session: AsyncSession,
        *,
        session_id: str,
        question: str,
        answer: str,
        citations: list[dict[str, Any]],
        rewritten_question: str | None,
        abstained: bool,
        intent: str,
    ) -> int: ...


class QueryRewriter(Protocol):
    """把指代型追问改写成独立问题（失败自动降级为原问题）。"""

    async def __call__(
        self, question: str, turns: Sequence[DialogueTurn]
    ) -> RewriteOutcome | None: ...


async def load_history(session: AsyncSession, session_id: str, *, limit: int) -> list[DialogueTurn]:
    """真实历史加载：`turn_index DESC LIMIT n` 再翻回正序。"""
    return await load_recent(session, session_id, limit=limit)


async def write_turn(
    session: AsyncSession,
    *,
    session_id: str,
    question: str,
    answer: str,
    citations: list[dict[str, Any]],
    rewritten_question: str | None,
    abstained: bool,
    intent: str,
) -> int:
    """真实落库：写 `conversations` 一行，返回轮次序号。"""
    row = await save_turn(
        session,
        session_id=session_id,
        question=question,
        answer=answer,
        citations=citations,
        rewritten_question=rewritten_question,
        abstained=abstained,
        intent=intent,
    )
    return row.turn_index


async def rewrite_query(question: str, turns: Sequence[DialogueTurn]) -> RewriteOutcome | None:
    """真实改写：走 `LLMClient`（同步客户端，端点已在 async 上下文里，耗时很短）。"""
    if not turns:
        return None
    settings = get_settings()
    client = get_client()
    return await rewrite_question(question, list(turns), client=client, settings=settings)


def get_history_loader() -> HistoryLoader:
    return load_history


def get_turn_writer() -> TurnWriter:
    return write_turn


def get_rewriter() -> QueryRewriter:
    return rewrite_query


HistoryLoaderDep = Annotated[HistoryLoader, Depends(get_history_loader)]
TurnWriterDep = Annotated[TurnWriter, Depends(get_turn_writer)]
QueryRewriterDep = Annotated[QueryRewriter, Depends(get_rewriter)]

"""W4-D6：向量检索（只负责"查"，不负责 HTTP）。

为什么把检索单独放一个模块、而不是写在路由闭包里？
1. 路由层只该做"参数校验 + 组装响应"，SQL 细节放这里，测试可以直接连库跑；
2. D6 下半的调试页、W5 的混合检索（BM25 + RRF）、W6 的评测脚本都会复用同一个
   `search_chunks`。如果它长在 `create_app()` 的闭包里，上面这些东西只能复制粘贴。

排序用的是**余弦距离**（pgvector 的 `<=>`），必须和 D1 建索引时选的
`vector_cosine_ops` 一致：操作符类（索引）和查询操作符不一致时，Postgres
不会用这个 HNSW 索引，会退化成顺序扫描 —— 功能对、性能错，最难查的一种 bug。
这点在 `docs/decisions-w4.md` D4 记过。

`distance` 是余弦距离（0 = 完全同向，1 = 正交，2 = 反向），`score` 只是给
调试页看的"越大越像"（`1 - distance`）。不做 clamp：负分本身是信息，
说明这两个向量方向相反。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from lab.db.models import Chunk, Document


@dataclass(frozen=True, slots=True)
class SearchHit:
    """一条检索结果：切片内容 + 溯源信息 + 距离。

    溯源字段（`document_id` / `filename` / `page` / `section`）不是"顺手带的"：
    W5 之后要做"引用溯源"，前端要在答案下面标出"(来源：某某.pdf 第 12 页)"，
    这些字段现在不返回，到时候就得改响应结构、连带改前端和测试。
    """

    chunk_id: int
    document_id: uuid.UUID
    filename: str
    doc_type: str
    page: int
    section: str | None
    kind: str
    content: str
    distance: float
    #: 精排分（qwen3-rerank 的 relevance_score）；没做精排时是 None。
    rerank_score: float | None = None

    @property
    def score(self) -> float:
        """相似度（越大越像），`1 - 余弦距离`。"""
        return 1.0 - self.distance


def _distance_expr(vector: Sequence[float]) -> ColumnElement[float]:
    """构造 `embedding <=> :vector` 表达式。

    `Chunk.embedding` 的注解是 `Mapped[list[float] | None]`，pgvector 挂上去的
    `cosine_distance` 比较器在 mypy 眼里不可见（SQLAlchemy 插件只认标准比较器），
    所以这里显式 `cast` 一次，而不是加 `# type: ignore` —— 后者会连"列名写错"
    这类真错误一起吞掉。
    """
    column = cast("Any", Chunk.embedding)
    return cast("ColumnElement[float]", column.cosine_distance(list(vector)))


async def search_chunks(
    session: AsyncSession,
    vector: Sequence[float],
    *,
    top_k: int = 5,
) -> list[SearchHit]:
    """按余弦距离返回最近邻切片，附带文档级溯源字段。

    `WHERE embedding IS NOT NULL` 是必须的：D5 允许"只解析不向量化"，
    库里可能存在还没有向量的切片（例如 embedding 服务临时挂掉时中断的文档）。
    不加这个条件，排序时 NULL 会排在末尾但白占 `LIMIT` 名额。
    """
    if top_k <= 0:
        raise ValueError(f"top_k 必须是正数，收到 {top_k}")

    distance = _distance_expr(vector).label("distance")
    statement = (
        select(
            Chunk.id,
            Chunk.doc_id,
            Document.filename,
            Document.doc_type,
            Chunk.page,
            Chunk.section,
            Chunk.kind,
            Chunk.content,
            distance,
        )
        .join(Document, Document.id == Chunk.doc_id)
        .where(Chunk.embedding.is_not(None))
        .order_by(distance)
        .limit(top_k)
    )
    rows = (await session.execute(statement)).all()
    return [
        SearchHit(
            chunk_id=int(chunk_id),
            document_id=document_id,
            filename=str(filename),
            doc_type=str(doc_type),
            page=int(page),
            section=None if section is None else str(section),
            kind=str(kind),
            content=str(content),
            distance=float(dist),
        )
        for chunk_id, document_id, filename, doc_type, page, section, kind, content, dist in rows
    ]

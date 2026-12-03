"""W4-D6：`search_chunks` 的 SQL 形状与结果映射（用假 session，不连库）。

为什么值得单测：这个函数是"检索质量"的唯一入口，两件事最容易悄无声息地坏掉 ——

1. 排序表达式变了（例如把余弦换成 L2），功能仍返回结果、但排序全错；
2. 行的列顺序和 `SearchHit` 的构造参数错位，字段会串（`page` 里放 `content`）。

这两类错误连"库里有数据"的集成测试都不一定抓得到（数据刚好有序、字段刚好等长时），
所以这里直接断言 SQL 文本里的关键片段 + 行映射逐字段对齐。

假 session 用 `cast(AsyncSession, ...)` 而不是 `# type: ignore`：后者会把
"函数签名真的变了"这种真错误一起吞掉，而 cast 只在测试这一处、且带注释说明原因。
"""

from __future__ import annotations

import uuid
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from lab.rag.search import SearchHit, search_chunks

_DOC_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")


class _Result:
    """`AsyncSession.execute()` 的返回值只需要 `.all()`。"""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[Any, ...]]:
        return self._rows


class _Session:
    """假 session：记录收到的 SQL，返回预置行。"""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> _Result:
        self.statements.append(statement)
        return _Result(self._rows)


def _session(rows: list[tuple[Any, ...]]) -> tuple[AsyncSession, _Session]:
    fake = _Session(rows)
    return cast("AsyncSession", fake), fake


async def test_rows_are_mapped_field_by_field() -> None:
    rows: list[tuple[Any, ...]] = [
        (11, _DOC_ID, "a.pdf", "pdf", 3, 7, "第一章 > 1.1", "text", "正文 A", 0.25),
        (22, _DOC_ID, "b.docx", "docx", 7, 0, None, "table", "| a | b |", 0.5),
    ]
    session, _ = _session(rows)

    hits = await search_chunks(session, [0.1] * 8, top_k=2)

    assert isinstance(hits[0], SearchHit)
    assert [hit.chunk_id for hit in hits] == [11, 22]
    assert hits[0].document_id == _DOC_ID
    assert hits[0].filename == "a.pdf"
    assert hits[0].doc_type == "pdf"
    assert hits[0].page == 3
    assert hits[0].chunk_index == 7
    assert hits[0].section == "第一章 > 1.1"
    assert hits[0].kind == "text"
    assert hits[0].content == "正文 A"
    assert hits[0].distance == pytest.approx(0.25)
    assert hits[0].score == pytest.approx(0.75)
    # section 允许为 None（第一个标题之前的正文），不能被转成字符串 "None"
    assert hits[1].section is None
    assert hits[1].kind == "table"


async def test_sql_uses_cosine_distance_nullsafe_filter_and_limit() -> None:
    session, fake = _session([])

    await search_chunks(session, [0.5] * 8, top_k=5)

    assert len(fake.statements) == 1
    sql = str(fake.statements[0])
    assert " <=> " in sql  # 余弦距离操作符，和 D4 的 vector_cosine_ops 必须一致
    assert "IS NOT NULL" in sql.upper()  # 跳过还没向量化的切片
    assert "JOIN documents" in sql  # 溯源字段来自 documents
    assert "LIMIT" in sql.upper()


async def test_order_by_is_the_distance_column() -> None:
    session, fake = _session([])

    await search_chunks(session, [0.5] * 8, top_k=1)

    sql = " ".join(str(fake.statements[0]).split())
    # 生成的 SQL 是 `ORDER BY distance`（ASC 是默认值，SQLAlchemy 不渲染），
    # 关键是必须按 distance 这个 label 排、且不是 DESC。
    assert "ORDER BY distance" in sql
    assert "DESC" not in sql.upper()


@pytest.mark.parametrize("top_k", [0, -1])
async def test_rejects_non_positive_top_k(top_k: int) -> None:
    session, fake = _session([])

    with pytest.raises(ValueError, match="top_k"):
        await search_chunks(session, [0.5] * 8, top_k=top_k)
    # 参数非法时不该发 SQL
    assert fake.statements == []

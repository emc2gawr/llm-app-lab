"""`index_document` 的入库主干与跨次运行向量缓存（`_known_from_db`）。

为什么这两块以前没测：跑 `index_document` 要真文件、真解析、真 embedding、真数据库，
在单测里像是"要集成测试才能碰"。其实它的每一条分支都可以用**假 session + 假
embedder** 精确钉住，而它恰恰是生产路径（`src/lab/api/rag_deps.py` 直接 import）：

1. `_known_from_db` 是**第二层缓存**（跨次运行）。它的 `setdefault` 语义错了不会报错，
   只会让"库里明明有向量，却又花钱算了一遍"——账单看得见，功能看不出问题。
2. `index_document` 主干是**唯一会把向量和词频一起写进去的地方**。顺序错了
   （先写词频再 flush、或者用还没生成的 chunk_id）就会留下"有文档没切片"或者
   "有向量没词频"的半成品，而且只在事后检索时表现为"召回莫名其妙地差"。
3. 缓存命中时不能再调 embedding —— 那是缓存存在的全部理由，也是最容易在重构中
   丢掉的一条（例如把 `plan_embeddings` 换成"直接对 unique 逐个 embed"）。

假 session 的边界刻意选在**SQLAlchemy 会话协议**上而不是 mock 掉整个函数：
`add` / `add_all` / `flush` / `execute` 才是 `index_document` 真正依赖的四个动作，
把它们记下来就能同时断言"写了什么"和"写的先后顺序"（词频必须在第二次 flush 之后）。

`cast("AsyncSession", ...)` 而不是 `# type: ignore`：和 `test_rag_search.py` 同一个理由 ——
cast 只在测试这一处，函数签名真的变了时 mypy 仍会报出来。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import docx
import pymupdf
import pytest
from sqlalchemy import Insert
from sqlalchemy.ext.asyncio import AsyncSession

from lab.core.config import Settings
from lab.db.models import Chunk, Document
from lab.rag.chunking import ChunkDraft, chunk_document
from lab.rag.cleaning import clean_document
from lab.rag.embedding.base import embedding_meta
from lab.rag.embedding.cache import MemoryEmbeddingCache, cache_key
from lab.rag.errors import EmptyTextLayerError
from lab.rag.indexing import _known_from_db, index_document
from lab.rag.parsing import parse_document
from lab.rag.types import ParsedDocument

_DIM = 1024
"""`ensure_embedding_dim` 要求配置维度等于 `EMBEDDING_DIM`，假 embedder 跟着它。"""

_SENTINEL = [0.0] * (_DIM - 1) + [1.0]
"""给"来自库里的缓存向量"用一个可辨认的值：出现在切片里就说明确实复用了。"""


# ----------------------------------------------------------------------
# 夹具：配置、真文件、假 session、假 embedder
# ----------------------------------------------------------------------
def _settings() -> Settings:
    return Settings.model_validate({"LLM_API_KEY": "sk-test", "EMBEDDING_API_KEY": ""})


def _write_docx(path: Path, *, sections: Sequence[tuple[str, Sequence[str]]]) -> Path:
    """造一份最小的 Word：每个 section 一个一级标题 + 若干正文段。"""
    document = docx.Document()
    for heading, paragraphs in sections:
        document.add_heading(heading, level=1)
        for paragraph in paragraphs:
            document.add_paragraph(paragraph)
    document.save(str(path))
    return path


def _write_pdf(path: Path, lines: Sequence[str]) -> Path:
    """造一页 PDF，正文从 y=120 开始 —— 避开 8% 边缘带，不会被当成页眉删掉。"""
    raw = pymupdf.open()
    page = raw.new_page()
    y = 120.0
    for line in lines:
        page.insert_text((72.0, y), line, fontsize=12, fontname="china-s")
        y += 20.0
    raw.save(path)
    raw.close()
    return path


def _write_page_number_only_pdf(path: Path) -> Path:
    """整页只有一个页码（落在顶部边缘带里）：清洗后必然一片空白。"""
    raw = pymupdf.open()
    page = raw.new_page()
    page.insert_text((72.0, 20.0), "- 1 -", fontsize=10)
    raw.save(path)
    raw.close()
    return path


def _drafts_for(path: Path) -> list[ChunkDraft]:
    """用真实链路算出这份文件应该切成哪些切片（为了让测试能预置缓存键）。"""
    settings = _settings()
    cleaned = clean_document(parse_document(path))
    return chunk_document(
        cleaned.document,
        chunk_size=settings.chunk_size,
        overlap=settings.chunk_overlap,
    )


class _Result:
    """`AsyncSession.execute()` 的返回值只需要 `.all()`。"""

    def __init__(self, rows: Sequence[tuple[Any, ...]]) -> None:
        self._rows = list(rows)

    def all(self) -> list[tuple[Any, ...]]:
        return self._rows


class _FakeSession:
    """记录 `index_document` 的四个动作（add / add_all / flush / execute）。

    `events` 的顺序就是断言"词频写在向量之后、且 chunk_id 已经拿得到"的证据；
    没有 `rollback`、但有一个会计数的 `commit`：索引层不该自己提交事务。
    """

    def __init__(
        self,
        *,
        known_rows: Sequence[tuple[Any, ...]] = (),
        existing: object | None = None,
    ) -> None:
        self._known_rows = list(known_rows)
        self._existing = existing
        self.events: list[str] = []
        self.selects: list[Any] = []
        self.documents: list[Document] = []
        self.chunks: list[Chunk] = []
        self.term_rows: list[dict[str, int | str]] = []
        self.flushes = 0
        self.commits = 0
        # chunks.id 是 BigInteger 自增；假 session 自己发号，模拟 flush 之后的
        # "server_default 才生成主键"这个事实。
        self._next_chunk_id = 501
        # 用 `id(instance)` 记住"已经发过主键"，避免去读 ORM 属性判断 None
        # （`Mapped[uuid.UUID]` 在类型上是非 Optional 的，读它会误导类型检查）。
        self._assigned: set[int] = set()

    # -- 查询 / 写入 ------------------------------------------------------
    async def scalar(self, statement: Any) -> object | None:
        self.selects.append(statement)
        self.events.append("scalar:document")
        return self._existing

    def add(self, instance: Any) -> None:
        self._track(instance)
        self.events.append(f"add:{type(instance).__name__}")

    def add_all(self, instances: Sequence[Any]) -> None:
        for instance in instances:
            self._track(instance)
        self.events.append(f"add_all:{len(instances)}")

    async def flush(self) -> None:
        self.flushes += 1
        self.events.append(f"flush:{self.flushes}")
        for document in self.documents:
            if id(document) not in self._assigned:
                document.id = uuid.uuid4()
                self._assigned.add(id(document))
        for chunk in self.chunks:
            if id(chunk) not in self._assigned:
                chunk.id = self._next_chunk_id
                self._next_chunk_id += 1
                self._assigned.add(id(chunk))

    async def commit(self) -> None:
        self.commits += 1

    async def execute(self, statement: Any, parameters: Any = None) -> _Result:
        if isinstance(statement, Insert):
            self.term_rows.extend(parameters)
            self.events.append(f"insert_terms:{len(parameters)}")
            return _Result([])
        self.selects.append(statement)
        self.events.append("select:known_embeddings")
        return _Result(self._known_rows)

    def _track(self, instance: Any) -> None:
        if isinstance(instance, Document):
            self.documents.append(instance)
        elif isinstance(instance, Chunk):
            self.chunks.append(instance)


class _RecordingEmbedder:
    """记下每一次 embed 的入参 —— "缓存命中时不该再调它"靠这个断言。"""

    def __init__(self, *, dim: int = _DIM, model: str = "fake-embedding-model") -> None:
        self._dim = dim
        self._model = model
        self.calls: list[list[str]] = []

    @property
    def dim(self) -> int:
        return self._dim

    @property
    def model(self) -> str:
        return self._model

    @property
    def provider(self) -> str:
        return "fake"

    @property
    def api_calls(self) -> int:
        return len(self.calls)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[float(len(text))] + [0.25] * (self._dim - 1) for text in texts]


def _session(fake: _FakeSession) -> AsyncSession:
    return cast("AsyncSession", fake)


# ----------------------------------------------------------------------
# _known_from_db：跨次运行的向量缓存
# ----------------------------------------------------------------------
async def test_known_from_db_skips_the_query_when_there_is_nothing_to_look_up() -> None:
    """空哈希列表必须早退：一份全是新文本的文档不该白跑一次 IN () 查询。"""
    session = _FakeSession(known_rows=[("h", [1.0])])

    assert await _known_from_db(_session(session), [], embedding_meta(_RecordingEmbedder())) == {}
    assert session.selects == []


async def test_known_from_db_maps_each_hash_to_a_float_tuple() -> None:
    """返回值是 `tuple[float, ...]`：`plan_embeddings` 与 `Chunk.embedding` 都吃这个形状。"""
    session = _FakeSession(known_rows=[("h1", [1.0, 2.0]), ("h2", [3])])

    known = await _known_from_db(
        _session(session), ["h1", "h2"], embedding_meta(_RecordingEmbedder())
    )

    assert known == {"h1": (1.0, 2.0), "h2": (3.0,)}
    assert all(isinstance(value, float) for vector in known.values() for value in vector)


async def test_known_from_db_keeps_the_first_row_per_hash() -> None:
    """`setdefault` 语义：同一 content_hash 有多条切片时只认第一条。

    重复文本在真实语料里很常见（模板免责声明、PPT 里的"谢谢"），取哪一条都不影响
    正确性，但**必须稳定**：一会儿取第一条一会儿取最后一条，会让"同一份文档重跑两次
    得到不同向量"，排查起来毫无头绪。
    """
    session = _FakeSession(known_rows=[("h1", [1.0]), ("h1", [9.0]), ("h1", [7.0])])

    known = await _known_from_db(_session(session), ["h1"], embedding_meta(_RecordingEmbedder()))

    assert known == {"h1": (1.0,)}


async def test_known_from_db_drops_rows_whose_vector_is_null() -> None:
    """`embedding IS NULL` 的切片代表"解析过但没算向量"，不能被当成算过了。"""
    session = _FakeSession(known_rows=[("h1", None), ("h2", [0.5])])

    known = await _known_from_db(
        _session(session), ["h1", "h2"], embedding_meta(_RecordingEmbedder())
    )

    assert known == {"h2": (0.5,)}


async def test_known_from_db_only_reads_hashed_chunks_that_have_vectors() -> None:
    """SQL 的两条过滤条件就是"第二层缓存"的定义，改掉了会静默多花钱。"""
    session = _FakeSession()

    space = embedding_meta(_RecordingEmbedder())
    await _known_from_db(_session(session), ["a", "b"], space)

    assert {"embedding": space} in session.selects[0].compile().params.values()

    sql = " ".join(str(session.selects[0]).split())
    assert "chunks.content_hash" in sql
    assert "chunks.embedding" in sql
    assert "IS NOT NULL" in sql.upper()
    assert "IN " in sql.upper()


# ----------------------------------------------------------------------
# index_document：主干（解析 → 清洗 → 切片 → 向量 → 入库）
# ----------------------------------------------------------------------
async def test_full_index_writes_document_chunks_and_term_frequencies(tmp_path: Path) -> None:
    path = _write_docx(
        tmp_path / "guide.docx",
        sections=[
            ("第一章 总则", ["企业知识库的检索从切片开始。"]),
            ("第二章 检索", ["混合检索把向量与关键词合并。"]),
        ],
    )
    session = _FakeSession()
    embedder = _RecordingEmbedder()

    stats = await index_document(_session(session), path, embedder=embedder, settings=_settings())

    assert stats.path == str(path)
    assert stats.skipped is False
    assert stats.chunk_count == 2
    assert stats.embedded_count == 2
    assert stats.reused_count == 0
    assert stats.api_calls == 1
    assert stats.document_id == session.documents[0].id

    document = session.documents[0]
    assert document.filename == "guide.docx"
    assert document.doc_type == "docx"
    assert document.status == "indexed"
    assert document.page_count == 1
    assert document.meta["page_mode"] == "synthetic"
    assert document.meta["chunk"]["chunk_size"] == _settings().chunk_size
    assert document.meta["chunk"]["count"] == 2
    assert document.meta["embedding"]["model"] == "fake-embedding-model"

    # 切片逐字段对齐：doc_id 必须来自第一次 flush 之后的 document.id。
    assert [chunk.doc_id for chunk in session.chunks] == [document.id] * 2
    assert [chunk.chunk_index for chunk in session.chunks] == [0, 1]
    assert all(chunk.embedding is not None for chunk in session.chunks)
    assert session.chunks[0].content.startswith("第一章 总则")
    assert session.chunks[1].content.startswith("第二章 检索")

    # 向量要和切片一一对应：embed 收到的文本顺序 = plan.to_embed 的顺序。
    assert embedder.calls == [[chunk.content for chunk in session.chunks]]


async def test_term_frequencies_are_written_after_chunk_ids_exist_in_the_same_session(
    tmp_path: Path,
) -> None:
    """词频与向量同一事务：词频行引用的 chunk_id 必须是 flush 之后才生成的主键。

    这条如果错了，症状是"检索能出向量结果、关键词一路完全没命中"，而且不会报错。
    """
    path = _write_docx(
        tmp_path / "terms.docx",
        sections=[("第一章 总则", ["企业知识库的检索从切片开始。"])],
    )
    session = _FakeSession()

    stats = await index_document(
        _session(session), path, embedder=_RecordingEmbedder(), settings=_settings()
    )

    # 顺序证据：document → flush → chunks → flush → 词频。
    assert session.events == [
        "scalar:document",
        "select:known_embeddings",
        "add:Document",
        "flush:1",
        "add_all:1",
        "flush:2",
        f"insert_terms:{len(session.term_rows)}",
    ]
    assert stats.chunk_count == 1

    # 内容证据：每个 chunk_id 都是发号器给的，没有一个是 None 或 0。
    chunk_ids = {chunk.id for chunk in session.chunks}
    assert None not in chunk_ids
    assert {row["chunk_id"] for row in session.term_rows} == chunk_ids
    assert session.term_rows, "至少要把切片里的词条写进 chunk_terms"
    assert all(isinstance(row["tf"], int) and row["tf"] > 0 for row in session.term_rows)

    # 事务边界留给调用方：索引层自己 commit 会让"整份文件要么全进要么全不进"失效。
    assert session.commits == 0


async def test_identical_chunks_are_embedded_only_once(tmp_path: Path) -> None:
    """重复文本只算一次钱：同一 content_hash 出现在两个切片里，embed 只该收到一段。

    真实语料里重复切片占 5%~15%（模板免责声明、重复的"谢谢"），这里用一个
    "同名小节出现两次"的最小文档复现它。
    """
    path = _write_docx(
        tmp_path / "duplicate.docx",
        sections=[("重复小节", ["同样的正文。"]), ("重复小节", ["同样的正文。"])],
    )
    session = _FakeSession()
    embedder = _RecordingEmbedder()

    stats = await index_document(_session(session), path, embedder=embedder, settings=_settings())

    assert stats.chunk_count == 2
    assert stats.embedded_count == 1
    assert len(embedder.calls) == 1
    assert len(embedder.calls[0]) == 1
    # 两个切片共享同一个向量，而不是其中一个拿到 None。
    first, second = session.chunks
    assert first.content_hash == second.content_hash
    assert first.embedding == second.embedding


async def test_vectors_already_in_the_database_are_reused_without_any_api_call(
    tmp_path: Path,
) -> None:
    """第二层缓存（跨次运行）：库里已有同 content_hash 的向量时，一次 embedding 都不发。"""
    path = _write_docx(
        tmp_path / "cached.docx",
        sections=[("第一章 总则", ["企业知识库的检索从切片开始。"])],
    )
    hashes = sorted({draft.content_hash for draft in _drafts_for(path)})
    session = _FakeSession(known_rows=[(content_hash, _SENTINEL) for content_hash in hashes])
    embedder = _RecordingEmbedder()

    stats = await index_document(_session(session), path, embedder=embedder, settings=_settings())

    assert embedder.calls == []
    assert stats.embedded_count == 0
    assert stats.reused_count == len(hashes)
    assert stats.api_calls == 0
    assert all(chunk.embedding == _SENTINEL for chunk in session.chunks)


async def test_process_memory_cache_is_checked_before_the_database(tmp_path: Path) -> None:
    """第一层缓存（同一进程内的重复文本）：内存里命中就不必再查库、更不必算。"""
    path = _write_docx(
        tmp_path / "memory.docx",
        sections=[("第一章 总则", ["企业知识库的检索从切片开始。"])],
    )
    hashes = sorted({draft.content_hash for draft in _drafts_for(path)})
    cache = MemoryEmbeddingCache()
    embedder = _RecordingEmbedder()
    for content_hash in hashes:
        cache.put(cache_key(embedding_meta(embedder), content_hash), _SENTINEL)
    session = _FakeSession()

    stats = await index_document(
        _session(session), path, embedder=embedder, cache=cache, settings=_settings()
    )

    assert embedder.calls == []
    assert stats.embedded_count == 0
    assert stats.reused_count == len(hashes)
    assert session.term_rows, "复用向量不等于跳过词频：两件事必须都做"


async def test_document_without_page_mode_falls_back_to_unknown(tmp_path: Path) -> None:
    """PDF 解析器不写 `page_mode`，`documents.meta` 里必须是 `"unknown"` 而不是缺键。

    缺键会让下游 `meta.get("page_mode")` 拿到 None，按模式分组的实验统计直接少一类。
    """
    path = _write_pdf(
        tmp_path / "manual.pdf",
        ["设备手册正文第一段，讲开机顺序。", "第二段仍然属于同一页内容。"],
    )
    session = _FakeSession()

    stats = await index_document(
        _session(session), path, embedder=_RecordingEmbedder(), settings=_settings()
    )

    assert stats.skipped is False
    document = session.documents[0]
    assert document.doc_type == "pdf"
    assert document.meta["page_mode"] == "unknown"
    assert document.meta["clean"]["chars_after"] > 0


async def test_empty_after_cleaning_raises_with_the_filename_and_writes_nothing(
    tmp_path: Path,
) -> None:
    """清洗完没有正文：必须显式失败，而不是往库里塞一份零切片的文档。"""
    path = _write_page_number_only_pdf(tmp_path / "scan.pdf")
    session = _FakeSession()
    embedder = _RecordingEmbedder()

    with pytest.raises(EmptyTextLayerError) as excinfo:
        await index_document(_session(session), path, embedder=embedder, settings=_settings())

    assert excinfo.value.code == "empty_text_layer"
    assert embedder.calls == []
    assert session.documents == []
    assert session.chunks == []
    assert session.term_rows == []
    assert session.commits == 0


async def test_empty_draft_list_raises_with_the_filename_in_the_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`chunk_document` 返回空时的兜底：detail 必须带文件名，否则日志里查不出是哪份。

    正常情况下 `clean_document` 会先抛出"清洗后没有正文"，这里是**第二道**防线：
    一旦切片器因为参数或 bug 返回空列表，绝不能带着 0 个切片建一条 document 记录。
    """
    path = _write_docx(
        tmp_path / "empty-drafts.docx",
        sections=[("第一章 总则", ["正文内容足够长，清洗不会失败。"])],
    )
    session = _FakeSession()
    embedder = _RecordingEmbedder()

    def _no_drafts(document: ParsedDocument, *, chunk_size: int, overlap: int) -> list[ChunkDraft]:
        return []

    monkeypatch.setattr("lab.rag.indexing.chunk_document", _no_drafts)

    with pytest.raises(EmptyTextLayerError) as excinfo:
        await index_document(_session(session), path, embedder=embedder, settings=_settings())

    assert excinfo.value.code == "empty_text_layer"
    assert path.name in (excinfo.value.detail or "")
    assert embedder.calls == []
    # 只发生过一次"这份文件入库了吗"的查询，没有任何写入。
    assert session.events == ["scalar:document"]
    assert session.documents == []
    assert session.chunks == []
    assert session.term_rows == []


async def test_shared_cache_never_reuses_vectors_from_another_model(tmp_path: Path) -> None:
    path = _write_docx(
        tmp_path / "document.docx",
        sections=[("向量模型", ["这段文本会被重复向量化。"])],
    )
    cache = MemoryEmbeddingCache()
    first = _RecordingEmbedder()
    other = _RecordingEmbedder(model=first.model + "-new")
    await index_document(_session(_FakeSession()), path, embedder=first, cache=cache)

    same_model = await index_document(_session(_FakeSession()), path, embedder=first, cache=cache)
    other_model = await index_document(_session(_FakeSession()), path, embedder=other, cache=cache)

    assert same_model.embedded_count == 0
    assert other_model.embedded_count > 0
    assert other_model.reused_count == 0

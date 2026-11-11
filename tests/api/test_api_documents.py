"""W7：`GET /v1/documents` 与 `DELETE /v1/documents/{id}` 的 HTTP 契约。

分层理由（与 `test_api_rag.py` 一致）：这一层只验契约 —— 状态码、
响应形状、错误 code、以及「列表里每个字段从哪来」。SQL 形状由
`tests/unit/test_rag_documents.py` 断言，真解析/真写库由 `scripts/api_smoke.sh` 覆盖。

**不造假的 AsyncSession**：`JSONB` / `gen_random_uuid()` / `BigInteger` 都不是
SQLite 认的东西，为了在单测里跑真 SQL 得引 aiosqlite + 一堆类型兼容层，
成本比被测代码还高。所以这里替换的是 `get_rag_session`（返回一个只实现
`execute` 的假对象），断言落在「端点怎么用查询结果」上。

删除方向的断言重点是**没有删磁盘文件**：用户明确要求「删除不用连磁盘原文件
一起删」，所以那条分支必须有测试钉住，否则以后有人"顺手补全"就把这条约定
改掉了，而且删文件不可逆。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab.api.main import create_app
from lab.api.rag_deps import get_rag_session
from lab.api.rag_routes import display_name

_DOC_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")
_MISSING_ID = uuid.UUID("99999999-8888-7777-6666-555555555555")
_NOW = datetime(2026, 11, 10, 16, 24, 25, tzinfo=UTC)


class _Row:
    """同时扮演列表查询的行与 `Document` 实例。

    属性先声明注解再 `setattr`：本仓 mypy 开着 `disallow_untyped_defs`，
    动态塞进去的属性它一律看不见，会把「端点读了 row.filename」判成 attr-defined。
    """

    id: Any
    filename: str
    page_count: int | None
    status: str
    created_at: datetime

    def __init__(self, **kwargs: Any) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)


class _FakeResult:
    """`session.execute()` 的返回值：`all()` 给行、`scalar_one()` 给一个数。"""

    def __init__(self, *, rows: list[Any] | None = None, scalar: int = 0) -> None:
        self._rows: list[Any] = [] if rows is None else rows
        self._scalar = scalar

    def all(self) -> list[Any]:
        return self._rows

    def scalar_one(self) -> int:
        return self._scalar


class _FakeSession:
    """只实现端点用到的几个方法，`execute` 按调用顺序吐预设结果。

    用**队列**而不是按次数 if/else：列表端点会先查行、再查 total，删除端点
    先查切片数 —— 顺序变了（比如以后加个过滤查询）这层替身会立刻报
    `IndexError` 而不是悄悄返回错的东西。
    """

    def __init__(
        self,
        *,
        results: list[_FakeResult] | None = None,
        document: _Row | None = None,
    ) -> None:
        self._results = list(results or [])
        self._document = document
        self.executed = 0
        self.deleted: list[Any] = []
        self.flushed = 0
        self.commits = 0

    async def execute(self, statement: Any) -> _FakeResult:
        self.executed += 1
        return self._results.pop(0)

    async def get(self, model: Any, pk: Any) -> _Row | None:
        return self._document

    async def delete(self, instance: Any) -> None:
        self.deleted.append(instance)

    async def flush(self) -> None:
        self.flushed += 1

    async def commit(self) -> None:
        self.commits += 1


def _client_with(session: _FakeSession) -> TestClient:
    app = create_app()

    async def _override() -> AsyncIterator[_FakeSession]:
        yield session

    app.dependency_overrides[get_rag_session] = _override
    return TestClient(app)


def _document(**overrides: Any) -> _Row:
    defaults: dict[str, Any] = {
        "id": _DOC_ID,
        "filename": "3e67fc1a9977715a-smoke-rag.pdf",
        "page_count": 7,
        "status": "indexed",
        "created_at": _NOW,
    }
    defaults.update(overrides)
    return _Row(**defaults)


def test_list_documents_returns_fields_the_ui_needs(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """列表响应必须带齐界面那七列：名称 / 时间 / 后缀 / 大小 / 页数 / 切片数 / 状态。"""
    import lab.api.rag_routes as rag_routes

    # 空的上传目录：库里这条记录对应的文件「不在磁盘上」，这是 22 份文档里
    # 17 份的真实状态。不 patch 的话会 stat 到仓库里真有的那个 350 KB 文件，
    # 断言就变成了「本机恰好有这个文件」的巧合。
    empty_uploads = tmp_path / "uploads"
    empty_uploads.mkdir()
    monkeypatch.setattr(rag_routes, "upload_dir", lambda: empty_uploads)

    rows = [
        (_DOC_ID, "3e67fc1a9977715a-smoke-rag.pdf", 7, "indexed", _NOW, 12),
    ]
    session = _FakeSession(
        results=[
            _FakeResult(rows=rows),
            _FakeResult(scalar=22),
        ]
    )
    client = _client_with(session)

    response = client.get("/v1/documents")

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 22
    assert len(body["documents"]) == 1

    item = body["documents"][0]
    assert item["display_name"] == "smoke-rag.pdf"
    assert item["suffix"] == "pdf"
    assert item["page_count"] == 7
    assert item["chunk_count"] == 12
    assert item["status"] == "indexed"
    # 文件不在磁盘上时大小是 null 而不是 0 —— null 在界面上显示「—」，
    # 0 会显示「0 B」，两件事不能混。
    assert item["size_bytes"] is None


def test_list_documents_fills_zero_for_nullable_page_count(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`page_count` 允许 NULL；列表里填 0，字段本身保持非空（调用处不用写 `?? 0`）。"""
    import lab.api.rag_routes as rag_routes

    empty_uploads = tmp_path / "uploads"
    empty_uploads.mkdir()
    monkeypatch.setattr(rag_routes, "upload_dir", lambda: empty_uploads)

    session = _FakeSession(
        results=[
            _FakeResult(rows=[(_DOC_ID, "a.pdf", None, "pending", _NOW, 0)]),
            _FakeResult(scalar=1),
        ]
    )

    item = client_get_documents(session)

    assert item["page_count"] == 0
    assert item["chunk_count"] == 0


def client_get_documents(session: _FakeSession) -> dict[str, Any]:
    """取列表里的第一条，省掉每个用例都写一遍嵌套下标。"""
    client = _client_with(session)
    return client.get("/v1/documents").json()["documents"][0]


def test_list_documents_reports_disk_size_when_file_exists(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """磁盘上真有文件时，`size_bytes` 必须是真实字节数 —— 界面那一列靠它。"""
    import lab.api.rag_routes as rag_routes

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "3e67fc1a9977715a-smoke-rag.pdf").write_bytes(b"x" * 2048)
    monkeypatch.setattr(rag_routes, "upload_dir", lambda: uploads)

    session = _FakeSession(
        results=[
            _FakeResult(rows=[(_DOC_ID, "3e67fc1a9977715a-smoke-rag.pdf", 7, "indexed", _NOW, 12)]),
            _FakeResult(scalar=1),
        ]
    )

    item = client_get_documents(session)

    assert item["size_bytes"] == 2048


def test_delete_document_removes_row_but_keeps_the_file(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """删除只删库里那行；磁盘原文件**必须保留**（用户明确要求的语义）。"""
    import lab.api.rag_routes as rag_routes

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    original = uploads / "3e67fc1a9977715a-smoke-rag.pdf"
    original.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(rag_routes, "upload_dir", lambda: uploads)

    session = _FakeSession(
        results=[_FakeResult(scalar=12)],
        document=_document(),
    )
    client = _client_with(session)

    response = client.delete(f"/v1/documents/{_DOC_ID}")

    assert response.status_code == 200
    body = response.json()
    assert body["deleted"] == str(_DOC_ID)
    assert body["deleted_chunks"] == 12
    # 没有 deleted_file 字段了 —— 磁盘文件从来不该被这个端点碰。
    assert "deleted_file" not in body

    assert len(session.deleted) == 1
    assert session.flushed == 1
    assert session.commits == 1
    assert original.is_file(), "删除文档不该销毁磁盘上的原文件"


def test_delete_missing_document_is_404_not_500() -> None:
    """找不到是「那个东西不存在」，不是服务坏了。"""
    client = _client_with(_FakeSession(document=None))

    response = client.delete(f"/v1/documents/{_MISSING_ID}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "document_not_found"


def test_delete_rejects_non_uuid_path() -> None:
    """路径参数声明成 uuid，非 uuid 是 422（请求格式错），不是 404。"""
    client = _client_with(_FakeSession())

    response = client.delete("/v1/documents/not-a-uuid")

    assert response.status_code == 422


def test_display_name_strips_only_real_content_address_prefix() -> None:
    """内容寻址前缀只在**确实匹配 16 位十六进制**时才剥。

    无条件按第一个 `-` 切会把 `arxiv-2109.01652-rag.pdf` 截成
    `2109.01652-rag.pdf` —— 这个文件名在库里真实存在（W6 的 arXiv 语料）。
    """
    assert display_name("3e67fc1a9977715a-smoke-rag.pdf") == "smoke-rag.pdf"
    assert (
        display_name("arxiv-2109.01652-finetuned-language-models.pdf")
        == "arxiv-2109.01652-finetuned-language-models.pdf"
    )
    assert (
        display_name("pbc-monetary-policy-report-2026q1.pdf")
        == "pbc-monetary-policy-report-2026q1.pdf"
    )
    # 剥完不能变空串（极端但合法的文件名）。
    assert display_name("0123456789abcdef-.pdf") == ".pdf"

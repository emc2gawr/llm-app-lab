"""W4-D6：`POST /v1/documents` 与 `GET /v1/search` 的 HTTP 契约。

这一层**只验契约**：状态码、响应字段、错误 code 映射、依赖注入是否接对。
不连数据库、不发网络、不落盘 ——

- 真解析/清洗/切片/写库由 `scripts/api_smoke.sh` 连真库端到端验；
- 想在这里连库，就得为每个断言准备一份真 pgvector 数据，测试会从"3 秒"变成"3 分钟"，
  而且 CI 的 check job 里没有数据库（db job 才有）。

所以 `get_indexer` / `get_searcher` 被换成假可调用对象，`save_upload` 被换成写
`tmp_path` 的替身 —— 这是 D16 决策 7 的直接后果，也顺便验证了"依赖注入点选得对不对"。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from lab.api import rag_routes
from lab.api.main import create_app
from lab.api.rag_deps import (
    get_embedder,
    get_hybrid_searcher,
    get_indexer,
    get_rag_session,
    get_searcher,
)
from lab.core.config import get_settings
from lab.rag.embedding import Embedder
from lab.rag.errors import (
    DocumentTooLargeError,
    EmbeddingNotConfiguredError,
    EmptyTextLayerError,
)
from lab.rag.indexing import IndexStats
from lab.rag.lexical import BM25Params
from lab.rag.search import SearchHit

_DIM = 8
_DOC_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")


class _FakeEmbedder:
    """满足 `Embedder` 协议的最小实现（`dim` / `api_calls` / `embed`）。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        self._error = error
        self.calls: list[list[str]] = []

    @property
    def dim(self) -> int:
        return _DIM

    @property
    def model(self) -> str:
        return "fake-embedding"

    @property
    def provider(self) -> str:
        return "api"

    @property
    def api_calls(self) -> int:
        return len(self.calls)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if self._error is not None:
            raise self._error
        return [[0.25] * _DIM for _ in texts]


class _FakeSession:
    """只实现端点用到的三个方法：`commit` / `get` / （读操作由假 session 免掉）。"""

    def __init__(self, *, existing: object | None = None) -> None:
        self.committed = 0
        self._existing = existing

    async def commit(self) -> None:
        self.committed += 1

    async def get(self, model: object, ident: object) -> object | None:
        return self._existing


def _stats(*, skipped: bool = False, chunk_count: int = 12) -> IndexStats:
    return IndexStats(
        path="/tmp/x/report.pdf",
        document_id=_DOC_ID,
        skipped=skipped,
        page_count=0 if skipped else 3,
        chunk_count=0 if skipped else chunk_count,
        embedded_count=0 if skipped else chunk_count,
        reused_count=0,
        api_calls=0,
        elapsed_ms=1.5,
    )


def _hit(*, distance: float = 0.2, page: int = 4) -> SearchHit:
    return SearchHit(
        chunk_id=7,
        document_id=_DOC_ID,
        filename="report.pdf",
        doc_type="pdf",
        page=page,
        section="第三章 > 3.2 模型",
        kind="text",
        content="这是一段命中的正文。",
        distance=distance,
    )


def _client(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    stats: IndexStats | None = None,
    hits: list[SearchHit] | None = None,
    indexer_error: Exception | None = None,
    embedder_error: Exception | None = None,
    existing: object | None = None,
    patch_save: bool = True,
) -> tuple[TestClient, _FakeSession, _FakeEmbedder, dict[str, object]]:
    """构造一个把四个依赖全部换掉的 app，返回 client + 可断言的替身。"""
    app = create_app()
    session = _FakeSession(existing=existing)
    embedder = _FakeEmbedder(error=embedder_error)
    seen: dict[str, object] = {}

    async def _session_override() -> AsyncIterator[_FakeSession]:
        yield session

    async def _index(
        sess: object,
        path: Path,
        *,
        embedder: object = None,
    ) -> IndexStats:
        seen["index_path"] = path
        seen["index_embedder"] = embedder
        if indexer_error is not None:
            raise indexer_error
        assert stats is not None
        return stats

    async def _search(
        sess: object,
        vector: Sequence[float],
        *,
        top_k: int,
    ) -> list[SearchHit]:
        seen["search_vector"] = list(vector)
        seen["search_top_k"] = top_k
        return hits if hits is not None else []

    app.dependency_overrides[get_rag_session] = _session_override
    app.dependency_overrides[get_embedder] = lambda: embedder
    app.dependency_overrides[get_indexer] = lambda: _index
    app.dependency_overrides[get_searcher] = lambda: _search

    async def _hybrid(
        sess: object,
        vector: Sequence[float],
        text: str,
        *,
        top_k: int,
        mode: str,
        rrf_k: int = 60,
        candidates: int | None = None,
        params: object = None,
    ) -> list[object]:
        seen["hybrid_mode"] = mode
        seen["hybrid_text"] = text
        seen["hybrid_top_k"] = top_k
        seen["hybrid_rrf_k"] = rrf_k
        seen["hybrid_candidates"] = candidates
        seen["hybrid_params"] = params
        return []

    app.dependency_overrides[get_hybrid_searcher] = lambda: _hybrid
    if patch_save:
        # 默认把落盘换成 tmp_path：单测不许往仓库的 data/uploads/ 里写东西
        monkeypatch.setattr(
            rag_routes,
            "save_upload",
            lambda name, data: tmp_path / f"{len(data):04d}-{name}",
        )
    return TestClient(app), session, embedder, seen


def _post_file(client: TestClient, name: str = "report.pdf", data: bytes = b"%PDF-1.4") -> Response:
    return client.post(
        "/v1/documents",
        files={"file": (name, data, "application/octet-stream")},
    )


def test_upload_creates_document_and_commits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, session, _, seen = _client(monkeypatch, tmp_path, stats=_stats())

    response = _post_file(client)

    assert response.status_code == 201
    body = response.json()
    assert body["document_id"] == str(_DOC_ID)
    assert body["created"] is True
    assert body["status"] == "indexed"
    assert body["page_count"] == 3
    assert body["chunk_count"] == 12
    assert body["embedded_count"] == 12
    assert body["doc_type"] == "pdf"
    assert body["filename"].endswith("report.pdf")
    assert body["took_ms"] >= 0
    # 事务边界在端点：index 只 flush，commit 必须发生过一次
    assert session.committed == 1
    assert seen["index_embedder"] is not None


def test_upload_duplicate_returns_200_and_skips(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    existing = SimpleNamespace(page_count=7, filename="0200-report.pdf")
    client, session, _, _ = _client(
        monkeypatch, tmp_path, stats=_stats(skipped=True), existing=existing
    )

    response = _post_file(client)

    assert response.status_code == 200
    body = response.json()
    assert body["created"] is False
    assert body["status"] == "skipped"
    assert body["chunk_count"] == 0
    # 跳过分支要用库里已有的页数/文件名，而不是返回 0
    assert body["page_count"] == 7
    assert body["filename"] == "0200-report.pdf"
    assert session.committed == 1


def test_upload_rejects_unsupported_suffix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, session, _, seen = _client(monkeypatch, tmp_path, stats=_stats())

    response = _post_file(client, name="notes.txt")

    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_format"
    assert "index_path" not in seen  # 挡在解析之前，索引根本没被调用
    assert session.committed == 0


def test_upload_rejects_missing_extension(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, _, _, _ = _client(monkeypatch, tmp_path, stats=_stats())

    response = _post_file(client, name="README")

    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_format"


def test_upload_rejects_oversized_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # 体积校验在 save_upload 里，所以这个用例**不替换** save_upload：
    # 只有让真实函数跑，才验证得到"校验真的在写盘之前"。
    client, session, _, _ = _client(monkeypatch, tmp_path, stats=_stats(), patch_save=False)
    monkeypatch.setattr("lab.rag.upload.MAX_UPLOAD_BYTES", 4)

    response = _post_file(client, data=b"%PDF-1.4 too large")

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "document_too_large"
    assert session.committed == 0
    assert issubclass(DocumentTooLargeError, Exception)


def test_upload_maps_parse_error_to_422(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, _, _, _ = _client(
        monkeypatch,
        tmp_path,
        stats=_stats(),
        indexer_error=EmptyTextLayerError("没有可用的文本层", detail="可能是扫描件"),
    )

    response = _post_file(client)

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "empty_text_layer"
    assert "扫描件" in body["error"]["detail"]


def test_upload_maps_missing_embedding_credentials_to_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _, _, _ = _client(
        monkeypatch,
        tmp_path,
        stats=_stats(),
        indexer_error=EmbeddingNotConfiguredError("没有配置 embedding 凭据"),
    )

    response = _post_file(client)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "embedding_not_configured"


def test_search_returns_hits_with_provenance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _, embedder, seen = _client(
        monkeypatch, tmp_path, hits=[_hit(distance=0.2), _hit(distance=0.6, page=9)]
    )

    response = client.get(
        "/v1/search", params={"q": "向量索引怎么建", "top_k": 2, "mode": "vector"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == "向量索引怎么建"
    assert body["top_k"] == 2
    assert body["dim"] == _DIM
    # 回显来自 embedder 对象本身，不是 .env 里的默认值：`EMBEDDING_PROVIDER=local`
    # 时真正干活的是 local_embedding_model，照着配置回显会长期显示一个没被调用过的名字。
    assert body["provider"] == "api"  # 这个替身的 provider
    assert body["model"] == "fake-embedding"
    assert len(body["hits"]) == 2
    first = body["hits"][0]
    assert first["document_id"] == str(_DOC_ID)
    assert first["filename"] == "report.pdf"
    assert first["page"] == 4
    assert first["section"] == "第三章 > 3.2 模型"
    assert first["kind"] == "text"
    assert first["distance"] == pytest.approx(0.2)
    assert first["score"] == pytest.approx(0.8)
    # 查询文本必须过一次 embedding；检索拿到的是向量不是字符串
    assert embedder.calls == [["向量索引怎么建"]]
    # 坑 1：精排默认开，粗排先取 rerank_candidates 一池，重排后才收敛到 top_k
    assert seen["search_top_k"] == 20
    assert seen["search_vector"] == [0.25] * _DIM


def test_search_default_top_k_is_five(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client, _, _, seen = _client(monkeypatch, tmp_path, hits=[])

    response = client.get("/v1/search", params={"q": "表格", "mode": "vector"})

    assert response.status_code == 200
    assert response.json()["top_k"] == 5
    assert seen["search_top_k"] == 20


@pytest.mark.parametrize("params", [{"q": ""}, {"q": "x", "top_k": 0}, {"q": "x", "top_k": 21}])
def test_search_validates_query_params(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, params: dict[str, object]
) -> None:
    client, _, _, seen = _client(monkeypatch, tmp_path)

    response = client.get("/v1/search", params=params)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert "search_top_k" not in seen


def test_search_maps_missing_embedding_credentials_to_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _, _, _ = _client(
        monkeypatch,
        tmp_path,
        embedder_error=EmbeddingNotConfiguredError("没有配置 embedding 凭据"),
    )

    response = client.get("/v1/search", params={"q": "任意查询"})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "embedding_not_configured"


def test_rag_routes_are_registered_in_openapi(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app()
    paths = app.openapi()["paths"]

    assert "/v1/documents" in paths
    assert "/v1/search" in paths
    assert paths["/v1/search"]["get"]["tags"] == ["rag"]


def test_fake_embedder_satisfies_protocol() -> None:
    # 只是让"假实现和协议不会漂移"这件事有个断言：协议加成员时这里会红。
    assert isinstance(_FakeEmbedder(), Embedder)


def test_search_coarse_pool_uses_rerank_candidates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """坑 1：开了精排就必须先粗排一大池，否则重排只能在 top_k 条里洗牌。"""
    client, _, _, seen = _client(monkeypatch, tmp_path, hits=[])

    response = client.get("/v1/search", params={"q": "表格", "mode": "vector", "top_k": 3})

    assert response.status_code == 200
    assert response.json()["top_k"] == 3
    assert seen["search_top_k"] == get_settings().rerank_candidates


def test_search_rerank_false_keeps_pool_equal_to_top_k(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _, _, seen = _client(monkeypatch, tmp_path, hits=[])

    response = client.get(
        "/v1/search", params={"q": "表格", "mode": "vector", "top_k": 3, "rerank": "false"}
    )

    assert response.status_code == 200
    assert seen["search_top_k"] == 3


def test_search_top_k_falls_back_to_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """坑 4：top_k 不传时必须读 Settings.TOP_K，而不是端点里写死的 5。"""
    client, _, _, seen = _client(monkeypatch, tmp_path, hits=[])
    patched = get_settings().model_copy(update={"top_k": 9})
    monkeypatch.setattr(rag_routes, "effective_settings", lambda: patched)

    response = client.get("/v1/search", params={"q": "表格", "mode": "vector", "rerank": "false"})

    assert response.status_code == 200
    assert response.json()["top_k"] == 9
    assert seen["search_top_k"] == 9


def test_search_forwards_retrieval_tuning_knobs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """坑 3：rrf_k / candidates / BM25 超参必须能从 HTTP 传进去（24 组实验的入口）。"""
    client, _, _, seen = _client(monkeypatch, tmp_path, hits=[])

    response = client.get(
        "/v1/search",
        params={
            "q": "货币政策",
            "rrf_k": 20,
            "candidates": 15,
            "bm25_k1": 1.5,
            "bm25_b": 0.4,
        },
    )

    assert response.status_code == 200
    assert seen["hybrid_rrf_k"] == 20
    assert seen["hybrid_candidates"] == 15
    tuned = seen["hybrid_params"]
    assert isinstance(tuned, BM25Params)
    assert (tuned.k1, tuned.b) == (1.5, 0.4)


@pytest.mark.parametrize(
    "extra",
    [{"rrf_k": 0}, {"candidates": 0}, {"candidates": 201}, {"bm25_k1": 0}, {"bm25_b": 1.5}],
)
def test_search_validates_retrieval_tuning_knobs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extra: dict[str, object]
) -> None:
    client, _, _, seen = _client(monkeypatch, tmp_path, hits=[])

    response = client.get("/v1/search", params={"q": "表格", **extra})

    assert response.status_code == 422
    assert "hybrid_top_k" not in seen


# ---------------------------------------------------------------------------
# W6.5 补 3：`GET /v1/index-info`
# ---------------------------------------------------------------------------


def test_index_info_reports_embedder_object_not_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """回显必须来自 embedder 对象，不是 `.env` 里的默认值。

    这是本轮修的「界面显示的模型是错的」那个 bug 的反向断言：只要这里回显的是
    `settings.embedding_model`，`EMBEDDING_PROVIDER=local` 的部署就会一直显示
    一个从没被调用过的模型名。
    """
    client, _, _, _ = _client(monkeypatch, tmp_path)

    response = client.get("/v1/index-info")

    assert response.status_code == 200
    body = response.json()
    assert body["embedding_provider"] == "api"  # 这个替身的 provider
    assert body["embedding_model"] == "fake-embedding"
    assert body["dim"] == _DIM


def test_index_info_reports_rerank_model_when_enabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """开了精排就报出真正会被调用的重排模型名（走客户端，不透传配置）。"""
    client, _, _, _ = _client(monkeypatch, tmp_path)
    patched = get_settings().model_copy(
        update={
            "rerank_enabled": True,
            "rerank_provider": "local",
            "local_rerank_model": "qwen.qwen3-reranker-4b",
        }
    )
    monkeypatch.setattr(rag_routes, "effective_settings", lambda: patched)

    body = client.get("/v1/index-info").json()

    assert body["rerank_enabled"] is True
    assert body["rerank_provider"] == "local"
    # 关键：不是 settings.rerank_model（那个是 "qwen3-rerank"，api 侧的默认值），
    # 而是 local 分支真正会用的那个名字。
    assert body["rerank_model"] == "qwen.qwen3-reranker-4b"


def test_index_info_omits_rerank_fields_when_disabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """关掉精排时不给一个「看起来还在用」的模型名。"""
    client, _, _, _ = _client(monkeypatch, tmp_path)
    patched = get_settings().model_copy(update={"rerank_enabled": False, "rerank_provider": "api"})
    monkeypatch.setattr(rag_routes, "effective_settings", lambda: patched)

    body = client.get("/v1/index-info").json()

    assert body["rerank_enabled"] is False
    assert body["rerank_provider"] is None
    assert body["rerank_model"] is None


def test_index_info_uses_rag_json_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`data/rag.json` 里的覆盖要在只读回显里生效：设置页改了精排模型，检索页不能还报旧值。"""
    client, _, _, _ = _client(monkeypatch, tmp_path)
    patched = get_settings().model_copy(
        update={
            "rerank_enabled": True,
            "rerank_provider": "api",
            "rerank_model": "qwen3.7-text-rerank",
        }
    )
    monkeypatch.setattr(rag_routes, "effective_settings", lambda: patched)

    body = client.get("/v1/index-info").json()

    assert body["rerank_provider"] == "api"
    assert body["rerank_model"] == "qwen3.7-text-rerank"


def test_index_info_does_not_touch_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """这个端点不该用 session 依赖。

    它是纯配置回显，把它绑在数据库上会让「Postgres 没起」也变成「看不了索引信息」——
    而用户正是在数据库连不上的时候最想知道当前配的是什么。
    """
    client, session, _, _ = _client(monkeypatch, tmp_path)

    client.get("/v1/index-info")

    assert session.committed == 0

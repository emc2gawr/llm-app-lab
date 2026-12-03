"""W8-B3：设置页「向量与精排」四个端点的 HTTP 契约。

照 `tests/api/test_api_settings.py` 的铺法：把覆盖文件指到 `tmp_path`，不连库、
不打网络，只验「状态码 / 字段 / 覆盖语义 / 缓存失效」这四件事。

三条最容易回归的契约，单独说明：

1. **`null` 与「缺省」不是一回事**。缺省 = 不改，`null` = 清掉这条覆盖。
   如果实现只看「值是不是 None」，那么「只想改精排开关」的请求会把
   embedding 的覆盖一起清掉 —— 用户看到的是「我改了一件事，另一件事也变了」。
2. **写完之后 embedder 必须重新构造**。`get_embedder` 是 `lru_cache`，
   不清就是「界面里改了模型，检索还是用旧模型」，而且不报错。
3. **没有数据库时 `index.state` 必须是 `unknown` 而不是 500**。
   这台机器上根本没有 postgres，设置页还是得能打开 —— 让它 500 等于把
   「改模型」这个唯一的补救手段也一起关掉。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import lab.rag_settings as rag_settings
from lab.api.main import create_app
from lab.api.rag_deps import get_embedder
from lab.api.rag_reindex_job import ReindexJob, get_reindex_job
from lab.core.config import get_settings
from lab.rag.reindex import ReindexReport

_API = "/admin/settings/rag"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """覆盖文件指到 tmp_path，embedder 与 settings 缓存前后都清干净。

    `get_embedder` 是跨用例的单例（`lru_cache`），不清的话上一个用例选的
    provider 会漏到下一个，症状是「单跑绿、整跑红」。
    """
    target = tmp_path / "data" / "rag.json"
    monkeypatch.setattr(rag_settings, "settings_path", lambda: target)
    monkeypatch.setenv("LLM_API_KEY", "sk-test-hermetic")
    get_settings.cache_clear()
    get_embedder.cache_clear()
    yield
    get_settings.cache_clear()
    get_embedder.cache_clear()


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def _broken_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """让「开 session」这一步直接炸，模拟没有 postgres 的机器。"""

    def boom() -> Any:
        raise OSError("connection refused")

    monkeypatch.setattr("lab.api.rag_settings_routes.get_sessionmaker", boom)


def test_get_reports_env_values_and_nothing_overridden(client: TestClient) -> None:
    """空覆盖时返回 `.env` 的值，`overridden == []`。"""
    response = client.get(_API)

    assert response.status_code == 200
    body = response.json()
    assert body["overridden"] == []
    assert body["embedding_provider"] in ("api", "local", "hash")
    assert isinstance(body["embedding_model"], str) and body["embedding_model"]
    assert body["dim"] == 1024
    assert body["rerank_provider"] in ("api", "local")
    assert isinstance(body["rerank_candidates"], int)
    assert isinstance(body["rerank_enabled"], bool)
    # 路由的响应形状必须和 `web/src/lib/api.ts` 里的 `RagSettingsResponse` 一致。
    assert set(body) == {
        "embedding_provider",
        "embedding_model",
        "dim",
        "rerank_provider",
        "rerank_model",
        "rerank_candidates",
        "rerank_enabled",
        "overridden",
        "index",
    }


def test_put_changes_embedding_provider_and_get_reads_it_back(client: TestClient) -> None:
    """`PUT` 改 provider 之后 `GET` 能读到，`overridden` 里正好只有它。"""
    written = client.put(_API, json={"embedding_provider": "hash"})

    assert written.status_code == 200
    assert written.json()["embedding_provider"] == "hash"
    assert written.json()["embedding_model"] == "hash-1024"
    assert written.json()["overridden"] == ["embedding_provider"]

    body = client.get(_API).json()
    assert body["embedding_provider"] == "hash"
    assert body["embedding_model"] == "hash-1024"
    assert body["overridden"] == ["embedding_provider"]
    # 维度不受 provider 影响：它来自数据库列，不是 embedding 实现。
    assert body["dim"] == 1024


def test_put_null_clears_that_override_only(client: TestClient) -> None:
    """`null` 只清掉那一条覆盖，其它覆盖原样保留，值回落到 `.env`。"""
    client.put(_API, json={"embedding_provider": "hash", "rerank_candidates": 7})
    assert client.get(_API).json()["overridden"] == [
        "embedding_provider",
        "rerank_candidates",
    ]

    cleared = client.put(_API, json={"rerank_candidates": None})

    assert cleared.status_code == 200
    assert cleared.json()["overridden"] == ["embedding_provider"]
    # 回落到 `.env` 的 20（`Settings.rerank_candidates` 的默认值）。
    assert cleared.json()["rerank_candidates"] == get_settings().rerank_candidates


def test_put_absent_field_does_not_touch_it(client: TestClient) -> None:
    """缺省的字段 = 不改。这条和上一条是同一个 `model_fields_set` 的两面。"""
    client.put(_API, json={"embedding_provider": "hash"})

    body = client.put(_API, json={"rerank_enabled": False}).json()

    assert body["rerank_enabled"] is False
    assert body["overridden"] == ["embedding_provider", "rerank_enabled"]
    assert body["embedding_provider"] == "hash"


def test_delete_clears_everything(client: TestClient) -> None:
    """`DELETE` 清空全部覆盖，回到 `.env` 的状态。"""
    client.put(_API, json={"embedding_provider": "hash", "rerank_model": "some-model"})
    assert client.get(_API).json()["overridden"]

    response = client.delete(_API)

    assert response.status_code == 200
    assert response.json()["overridden"] == []
    assert rag_settings.settings_path().exists() is False


def test_put_rejects_an_unknown_embedding_provider(client: TestClient) -> None:
    """非法 provider → 422 `invalid_rag_settings`（不是 500，也不是静默忽略）。"""
    response = client.put(_API, json={"embedding_provider": "dashscope"})

    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "invalid_rag_settings"
    assert "embedding_provider" in body["message"]


def test_put_rejects_an_out_of_range_candidate_count(client: TestClient) -> None:
    """候选数越界同样是 422：`Settings.rerank_candidates` 是 `ge=1, le=100`。"""
    response = client.put(_API, json={"rerank_candidates": 1000})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_rag_settings"


def test_put_rejects_an_empty_model_name(client: TestClient) -> None:
    """空串不是「清掉覆盖」的写法 —— 那件事要传 `null`。"""
    response = client.put(_API, json={"rerank_model": "   "})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_rag_settings"


def test_writes_invalidate_the_embedder_cache(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """写完之后 `get_embedder.cache_clear()` 必须被调过，否则「改了没生效」。"""
    calls: list[bool] = []
    real_clear = get_embedder.cache_clear

    def counting_clear() -> None:
        calls.append(True)
        real_clear()

    monkeypatch.setattr(get_embedder, "cache_clear", counting_clear)

    client.put(_API, json={"embedding_provider": "hash"})
    assert len(calls) == 1, "PUT 之后没有清 embedder 缓存"

    client.delete(_API)
    assert len(calls) == 2, "DELETE 之后没有清 embedder 缓存"


def test_get_reports_unknown_index_state_without_a_database(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没有数据库时 `index.state == "unknown"`，**不是 500**。"""
    _broken_database(monkeypatch)

    response = client.get(_API)

    assert response.status_code == 200
    index = response.json()["index"]
    assert index["state"] == "unknown"
    assert index["models"] == []
    assert index["documents"] == 0


def test_get_survives_the_database_raising_an_operational_error(
    client: TestClient,
) -> None:
    """连库抛 `OperationalError` 也是 `unknown`（真实环境里最常见的那一种）。

    上一条打的是 `OSError`，这一条打的是 SQLAlchemy 自己的异常类型 ——
    它**不是** `OSError` 的子类，所以光靠 `except OSError` 兜不住。
    """
    from sqlalchemy.exc import OperationalError

    def boom() -> Any:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    import pytest as _pytest

    with _pytest.MonkeyPatch.context() as patch:
        patch.setattr("lab.api.rag_settings_routes.get_sessionmaker", boom)
        response = client.get(_API)

    assert response.status_code == 200
    assert response.json()["index"] == {"state": "unknown", "models": [], "documents": 0}


def test_index_state_is_fresh_when_the_only_model_matches(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库里只有一个模型、且等于当前模型 → `fresh`。"""

    class _Scalars:
        def __init__(self, values: list[dict[str, Any]]) -> None:
            self._values = values

        def all(self) -> list[dict[str, Any]]:
            return self._values

    class _Result:
        def __init__(self, values: list[dict[str, Any]]) -> None:
            self._values = values

        def scalars(self) -> _Scalars:
            return _Scalars(self._values)

    class _Session:
        def __init__(self, values: list[dict[str, Any]]) -> None:
            self._values = values

        async def execute(self, _stmt: Any) -> _Result:
            return _Result(self._values)

        async def __aenter__(self) -> _Session:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

    current = client.get(_API).json()["embedding_model"]
    metas = [{"embedding": {"provider": "api", "model": current, "dim": 1024}}] * 3
    monkeypatch.setattr("lab.api.rag_settings_routes.get_sessionmaker", lambda: _Session)

    class _Factory:
        def __call__(self) -> _Session:
            return _Session(metas)

    monkeypatch.setattr("lab.api.rag_settings_routes.get_sessionmaker", lambda: _Factory())

    index = client.get(_API).json()["index"]

    assert index["state"] == "fresh"
    assert index["models"] == [current]
    assert index["documents"] == 3


def test_index_state_is_stale_when_models_disagree(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库里有多个模型（或只有别的模型）→ `stale`，并列出全部模型名。"""
    metas: list[dict[str, Any]] = [
        {"embedding": {"model": "text-embedding-v3"}},
        {"embedding": {"model": "another-embedding"}},
        # 没有 embedding 信息的旧记录：不该让整条判定崩掉。
        {},
        {"embedding": "not-a-dict"},
    ]

    class _Scalars:
        def all(self) -> list[dict[str, Any]]:
            return metas

    class _Result:
        def scalars(self) -> _Scalars:
            return _Scalars()

    class _Session:
        async def execute(self, _stmt: Any) -> _Result:
            return _Result()

        async def __aenter__(self) -> _Session:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

    monkeypatch.setattr("lab.api.rag_settings_routes.get_sessionmaker", lambda: _Session)

    index = client.get(_API).json()["index"]

    assert index["state"] == "stale"
    assert index["models"] == ["another-embedding", "text-embedding-v3"]
    assert index["documents"] == 4


def test_index_state_is_fresh_for_an_empty_library(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """空库 → `fresh`（没有历史向量，当前模型落地就是一致的），不是 `stale`。"""

    class _Scalars:
        def all(self) -> list[dict[str, Any]]:
            return []

    class _Result:
        def scalars(self) -> _Scalars:
            return _Scalars()

    class _Session:
        async def execute(self, _stmt: Any) -> _Result:
            return _Result()

        async def __aenter__(self) -> _Session:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

    monkeypatch.setattr("lab.api.rag_settings_routes.get_sessionmaker", lambda: _Session)

    assert client.get(_API).json()["index"] == {
        "state": "fresh",
        "models": [],
        "documents": 0,
    }


def test_a_broken_override_file_degrades_to_env_without_a_500(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """坏文件不让接口报废：按「没有覆盖」处理，仍然 200。"""
    target = rag_settings.settings_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{ this is not json", encoding="utf-8")
    _broken_database(monkeypatch)

    response = client.get(_API)

    assert response.status_code == 200
    assert response.json()["overridden"] == []


def test_openapi_document_lists_the_four_endpoints(client: TestClient) -> None:
    """OpenAPI 里必须能看见四个端点（前端照它生成的类型）。"""
    paths = client.get("/openapi.json").json()["paths"]

    assert set(paths[_API]) == {"get", "put", "delete"}
    assert set(paths[f"{_API}/models:discover"]) == {"post"}


def test_discover_returns_models_from_the_configured_upstream(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """发现模型成功：返回上游的 id 列表，`error` 是 None。"""
    monkeypatch.setenv("EMBEDDING_PROVIDER", "local")
    get_settings.cache_clear()
    get_embedder.cache_clear()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/models")
        return httpx.Response(200, json={"data": [{"id": "m-one"}, {"id": "m-two"}, {"bad": 1}]})

    real_client = httpx.Client

    def fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr("lab.api.rag_settings_routes.httpx.Client", fake_client)

    body = client.post(f"{_API}/models:discover", json={"provider": "local"}).json()

    assert body == {"models": ["m-one", "m-two"], "error": None}


def test_discover_reports_upstream_failure_without_raising(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """上游失败 → `{"models": [], "error": ...}`，**不是 5xx**。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    real_client = httpx.Client

    def fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr("lab.api.rag_settings_routes.httpx.Client", fake_client)

    response = client.post(f"{_API}/models:discover", json={"provider": "api"})

    assert response.status_code == 200
    body = response.json()
    assert body["models"] == []
    assert body["error"] == "上游返回 503"


def test_discover_rejects_hash_because_it_has_no_upstream(client: TestClient) -> None:
    """`hash` 是本地确定性向量，没有 `/models` 可发现 → 422。"""
    response = client.post(f"{_API}/models:discover", json={"provider": "hash"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_rag_settings"


def test_settings_require_a_token_when_one_is_configured(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """配了 `API_TOKEN` 之后四个端点全部 401（`test_api_auth` 另有总表）。"""
    monkeypatch.setenv("API_TOKEN", "s3cret")
    get_settings.cache_clear()

    try:
        assert client.get(_API).status_code == 401
        assert client.put(_API, json={}).status_code == 401
        assert client.delete(_API).status_code == 401
        assert client.post(f"{_API}/models:discover", json={"provider": "local"}).status_code == 401
    finally:
        monkeypatch.delenv("API_TOKEN", raising=False)
        get_settings.cache_clear()


# —— 重建索引：状态机端点的 HTTP 契约（任务用假 runner，不连库、不打网络） ——


def _job_client(job: Any) -> TestClient:
    """把进程内单例换成测试任务；端点通过 `Depends(get_reindex_job)` 取。"""
    app = create_app()
    app.dependency_overrides[get_reindex_job] = lambda: job
    return TestClient(app)


async def _fast_runner(progress: Any, should_stop: Any) -> ReindexReport:
    progress(1, 1, 2)
    return ReindexReport(documents=1, chunks=2, embedded=2)


async def _blocking_runner(progress: Any, should_stop: Any) -> ReindexReport:
    progress(1, 1, 1)
    while not should_stop():
        await asyncio.sleep(0.01)
    return ReindexReport(documents=1, chunks=1, embedded=1, cancelled=True)


def test_reindex_starts_reports_conflict_and_cancels() -> None:
    job = ReindexJob(runner=_blocking_runner)
    client = _job_client(job)

    started = client.post(f"{_API}/reindex")
    assert started.status_code == 202
    assert started.json()["state"] == "running"

    for _ in range(100):
        if client.get(f"{_API}/reindex").json()["documents"] == 1:
            break
        time.sleep(0.01)

    again = client.post(f"{_API}/reindex")
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "reindex_conflict"

    status = client.get(f"{_API}/reindex")
    assert status.status_code == 200
    assert status.json()["state"] == "running"

    cancelled = client.post(f"{_API}/reindex/cancel")
    assert cancelled.status_code == 202
    assert cancelled.json()["cancelling"] is True


def test_reindex_finishes_and_reports_totals() -> None:
    job = ReindexJob(runner=_fast_runner)
    client = _job_client(job)

    assert client.post(f"{_API}/reindex").status_code == 202

    status: dict[str, Any] = {}
    for _ in range(100):
        status = client.get(f"{_API}/reindex").json()
        if status["state"] == "done":
            break
        time.sleep(0.02)

    assert status["state"] == "done"
    assert status["documents"] == 1
    assert status["chunks"] == 2
    assert status["failed"] == []


def test_reindex_cancel_without_running_job_is_409() -> None:
    client = _job_client(ReindexJob())

    response = client.post(f"{_API}/reindex/cancel")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "reindex_conflict"


def test_put_without_provider_resolves_it_from_the_model_name(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """界面上没有「本地/云端」了：只报模型名，后端按名字反查该用哪个服务。"""

    def fake_models(settings: Any, provider: str) -> tuple[list[str], None]:
        return (["m-local"], None) if provider == "local" else (["m-api"], None)

    monkeypatch.setattr("lab.api.rag_settings_routes._models_at", fake_models)

    saved = client.put(_API, json={"embedding_model": "m-api"})

    assert saved.status_code == 200
    assert saved.json()["embedding_provider"] == "api"

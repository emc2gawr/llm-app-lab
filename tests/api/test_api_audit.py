"""`/admin/audit` 端点的测试。

重点不在"能不能取到数据"（那是 `test_audit.py` 的活），而在**只有读、没有写**：
审计端点一旦有 POST，它就变成"谁都能往审计里写一条"的日志，那比没有审计更糟。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lab import audit


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """一份干净的审计库 + 一个不带数据库的应用。

    `create_app()` 需要 `LLM_API_KEY`；`conftest` 里已经有 `.env`，
    但为了让这个文件能单独跑，显式给一个。
    """
    db = tmp_path / "audit.sqlite3"
    monkeypatch.setattr(audit, "database_path", lambda: db)
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setenv("LAB_DATA_DIR", str(tmp_path))

    from lab.api.main import create_app

    return TestClient(create_app())


def test_list_is_empty_on_a_fresh_database(client: TestClient) -> None:
    response = client.get("/admin/audit")

    assert response.status_code == 200
    body = response.json()
    assert body["events"] == []
    assert body["count"] == 0
    assert body["has_more"] is False
    assert body["next_before_id"] is None


def test_list_returns_newest_first(client: TestClient) -> None:
    for index in range(3):
        audit.record("tool.call", outcome="ok", target=f"t{index}")

    body = client.get("/admin/audit").json()
    assert [event["target"] for event in body["events"]] == ["t2", "t1", "t0"]


def test_list_filters_by_action_and_outcome(client: TestClient) -> None:
    audit.record("tool.call", outcome="ok", target="a")
    audit.record("approval.decide", outcome="denied", target="b")

    body = client.get("/admin/audit?action=tool.call").json()
    assert [event["target"] for event in body["events"]] == ["a"]

    body = client.get("/admin/audit?outcome=denied").json()
    assert [event["target"] for event in body["events"]] == ["b"]


def test_list_has_more_and_cursor(client: TestClient) -> None:
    for index in range(5):
        audit.record("tool.call", outcome="ok", target=f"t{index}")

    first = client.get("/admin/audit?limit=2").json()
    assert len(first["events"]) == 2
    assert first["has_more"] is True
    assert first["next_before_id"] == first["events"][-1]["id"]

    second = client.get(f"/admin/audit?limit=2&before_id={first['next_before_id']}").json()
    assert [event["target"] for event in second["events"]] == ["t2", "t1"]


def test_has_more_is_false_on_the_last_page(client: TestClient) -> None:
    audit.record("tool.call", outcome="ok", target="only")

    body = client.get("/admin/audit?limit=2").json()
    assert body["count"] == 1
    assert body["has_more"] is False


def test_limit_is_bounded(client: TestClient) -> None:
    """越界直接 422 —— 静默截断会让调用方以为"全都在这儿了"。"""
    assert client.get("/admin/audit?limit=0").status_code == 422
    assert client.get("/admin/audit?limit=9999").status_code == 422


def test_before_id_must_be_positive(client: TestClient) -> None:
    assert client.get("/admin/audit?before_id=0").status_code == 422


def test_stats_echoes_the_closed_sets(client: TestClient) -> None:
    """前端筛选框要用这两个元组。让它走接口拿，而不是在 TS 里再抄一遍。"""
    audit.record("tool.call", outcome="ok")

    body = client.get("/admin/audit/stats").json()
    assert body["actions"] == list(audit.ACTIONS)
    assert body["outcomes"] == list(audit.OUTCOMES)
    assert body["counts"] == {"tool.call": 1}


def test_stats_on_empty_database(client: TestClient) -> None:
    body = client.get("/admin/audit/stats").json()

    assert body["counts"] == {}
    assert body["actions"] == list(audit.ACTIONS)


def test_there_is_no_write_endpoint(client: TestClient) -> None:
    """审计只读。

    `POST /admin/audit` 一旦存在，审计就变成"谁都能往里写一条"的日志 ——
    那比没有审计更糟：它会让人以为看到的记录是可信的。
    """
    paths = client.get("/openapi.json").json()["paths"]
    audit_paths = {path: sorted(verbs) for path, verbs in paths.items() if "audit" in path}

    assert audit_paths == {
        "/admin/audit": ["get"],
        "/admin/audit/stats": ["get"],
    }


def test_openapi_documents_the_filters(client: TestClient) -> None:
    """参数必须出现在文档里 —— 前端是靠文档写请求的，藏参数等于没这个功能。"""
    schema = client.get("/openapi.json").json()

    params = schema["paths"]["/admin/audit"]["get"]["parameters"]
    names = {param["name"] for param in params}
    assert {"action", "outcome", "target", "limit", "before_id"} <= names


def test_requires_token_when_auth_is_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """审计里全是"谁动了什么"，鉴权关着就等于把这份记录公开。

    注意 `get_settings()` 有 `lru_cache`：只 `setenv` 不 `cache_clear()`，
    建出来的 app 会继续看到"没配令牌"，这个用例就假绿了 —— 我第一次就是
    这么写的，它返回了 200。
    """
    from lab.core.config import get_settings

    db = tmp_path / "audit.sqlite3"
    monkeypatch.setattr(audit, "database_path", lambda: db)
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setenv("LAB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("API_TOKEN", "secret-token")
    get_settings.cache_clear()
    try:
        from lab.api.main import create_app

        with TestClient(create_app()) as client:
            response = client.get("/admin/audit", headers={"X-API-Token": "wrong"})
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "unauthorized"

            ok = client.get("/admin/audit", headers={"X-API-Token": "secret-token"})
            assert ok.status_code == 200
    finally:
        monkeypatch.delenv("API_TOKEN", raising=False)
        get_settings.cache_clear()

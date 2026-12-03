"""`/v1/web/status`：前端据此决定联网搜索开关是否可用。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from lab.api.main import create_app
from lab.core.config import Settings, get_settings


def _client(settings: Settings) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app)


def test_status_reports_configured() -> None:
    settings = Settings.model_validate(
        {
            "_env_file": None,
            "web_search_base_url": "http://searxng.test",
            "web_search_limit": 6,
            "web_fetch_max_chars": 1234,
        }
    )
    body = _client(settings).get("/v1/web/status").json()
    assert body == {
        "configured": True,
        "base_url": "http://searxng.test",
        "search_limit": 6,
        "fetch_max_chars": 1234,
    }


def test_status_reports_not_configured() -> None:
    settings = Settings.model_validate({"_env_file": None, "web_search_base_url": ""})
    body = _client(settings).get("/v1/web/status").json()
    assert body["configured"] is False
    assert body["base_url"] is None

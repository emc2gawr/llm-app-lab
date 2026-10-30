"""W2-D1：API 测试（FastAPI TestClient，不联网、不花钱）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from lab.api.main import create_app


def test_healthz() -> None:
    """健康检查返回 200 + 固定的服务标识。"""
    client = TestClient(create_app())

    resp = client.get("/healthz")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "llm-app-lab"
    assert body["version"] == "0.2.0"

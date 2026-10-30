"""W2-D4：请求 ID 中间件测试。"""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from lab.api.main import create_app
from lab.api.middleware import REQUEST_ID_HEADER, REQUEST_ID_MAX_LENGTH


def test_response_has_generated_request_id() -> None:
    """没有传 X-Request-ID 时，中间件生成 req- 前缀的 ID 并回传。"""
    client = TestClient(create_app())

    resp = client.get("/healthz")

    request_id = resp.headers.get(REQUEST_ID_HEADER)
    assert request_id is not None
    assert request_id.startswith("req-")
    assert 8 <= len(request_id) <= REQUEST_ID_MAX_LENGTH


def test_client_request_id_is_echoed() -> None:
    """客户端传来的合法 ID 原样复用，便于跨服务追踪。"""
    client = TestClient(create_app())

    resp = client.get("/healthz", headers={REQUEST_ID_HEADER: "client-trace-001"})

    assert resp.headers[REQUEST_ID_HEADER] == "client-trace-001"


def test_blank_or_too_long_request_id_is_replaced() -> None:
    """空白 / 超长 ID 不原样回传，防止日志注入或超长头。"""
    client = TestClient(create_app())

    blank = client.get("/healthz", headers={REQUEST_ID_HEADER: "   "})
    too_long = client.get("/healthz", headers={REQUEST_ID_HEADER: "x" * 129})

    for resp in (blank, too_long):
        request_id = resp.headers[REQUEST_ID_HEADER]
        assert request_id.startswith("req-")
        assert request_id != "x" * 129


def test_access_log_records_request_metadata(caplog: pytest.LogCaptureFixture) -> None:
    """访问日志包含 method/path/status/request_id，且不记录请求体。"""
    client = TestClient(create_app())

    with caplog.at_level(logging.INFO, logger="lab.api.access"):
        resp = client.get("/healthz", headers={REQUEST_ID_HEADER: "log-test-001"})

    assert resp.status_code == 200
    messages = [record.getMessage() for record in caplog.records if record.name == "lab.api.access"]
    assert any(
        "GET /healthz -> 200" in message and "request_id=log-test-001" in message
        for message in messages
    )


def test_cors_preflight_allows_origin() -> None:
    """开发默认允许跨域；预检响应也要带 request ID。"""
    client = TestClient(create_app())

    resp = client.options(
        "/healthz",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == "*"
    assert resp.headers[REQUEST_ID_HEADER].startswith("req-")


def test_cors_can_be_restricted_to_explicit_origins() -> None:
    """生产可以通过 create_app(cors_origins=[...]) 收紧白名单。"""
    client = TestClient(create_app(cors_origins=["https://app.example.com"]))

    allowed = client.options(
        "/healthz",
        headers={
            "Origin": "https://app.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    denied = client.options(
        "/healthz",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert allowed.headers["access-control-allow-origin"] == "https://app.example.com"
    assert "access-control-allow-origin" not in denied.headers

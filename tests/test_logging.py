"""W3-D2：结构化 JSON 日志测试。"""

from __future__ import annotations

import json
import logging
import sys

from lab.core.logging import JsonFormatter, setup_logging


def test_json_formatter_merges_extra_fields() -> None:
    """extra 里的 request_id / status 等字段要平铺到 JSON 顶层。"""
    record = logging.LogRecord(
        "lab.api.access",
        logging.INFO,
        __file__,
        10,
        "%s %s -> %s",
        ("GET", "/healthz", "200"),
        None,
    )
    record.event = "http_access"
    record.request_id = "req-abc"
    record.status = 200
    record.latency_ms = 12.3456

    payload = json.loads(JsonFormatter().format(record))

    assert payload["level"] == "INFO"
    assert payload["logger"] == "lab.api.access"
    assert payload["message"] == "GET /healthz -> 200"
    assert payload["event"] == "http_access"
    assert payload["request_id"] == "req-abc"
    assert payload["status"] == 200
    assert payload["latency_ms"] == 12.3456
    assert payload["ts"].endswith("Z")


def test_json_formatter_keeps_exception_text() -> None:
    """异常堆栈要作为字符串保留，方便日志平台按 traceback 搜索。"""
    try:
        raise ZeroDivisionError("boom")
    except ZeroDivisionError:
        exc_info = sys.exc_info()

    record = logging.LogRecord(
        "lab.core.usage",
        logging.ERROR,
        __file__,
        20,
        "boom",
        (),
        exc_info,
    )

    payload = json.loads(JsonFormatter().format(record))

    assert "ZeroDivisionError" in payload["exc_info"]
    assert payload["message"] == "boom"


def test_setup_logging_installs_json_formatter(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """create_app 传 json_format=True 时，handler 必须用 JsonFormatter。"""
    captured: dict[str, object] = {}

    def fake_basic_config(**kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(logging, "basicConfig", fake_basic_config)
    setup_logging("debug", json_format=True)

    assert captured["level"] == "DEBUG"
    handlers = captured["handlers"]
    assert isinstance(handlers, list)
    assert isinstance(handlers[0].formatter, JsonFormatter)

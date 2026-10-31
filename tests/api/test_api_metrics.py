"""W3-D2：`/metrics` 端点测试（HTTP 层，验证抓取语义而不是指标算法）。

指标算法本身在 `tests/unit/test_metrics.py`；这里只关心「中间件是否把请求
记进 registry」和「抓取自身是否被排除」这两件属于 HTTP 层的事。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from lab.api.main import create_app
from lab.core.metrics import MetricsRegistry


def test_metrics_endpoint_records_requests_but_not_scrapes() -> None:
    """业务请求会进指标，`/metrics` 自身的抓取不会污染 QPS。"""
    registry = MetricsRegistry()
    client = TestClient(create_app(metrics=registry))

    client.get("/healthz")
    response = client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    text = response.text
    assert 'llm_gateway_requests_total{method="GET",path="/healthz",status="200"} 1' in text
    assert 'path="/metrics"' not in text
    assert "llm_gateway_in_flight_requests 0" in text
    assert 'llm_gateway_request_duration_seconds_count{method="GET",path="/healthz"} 1' in text


def test_metrics_endpoint_records_404_errors() -> None:
    """错误状态码也要有独立样本，便于算 4xx/5xx 错误率。"""
    registry = MetricsRegistry()
    client = TestClient(create_app(metrics=registry))

    client.get("/does-not-exist")
    text = client.get("/metrics").text

    assert 'llm_gateway_requests_total{method="GET",path="/does-not-exist",status="404"} 1' in text

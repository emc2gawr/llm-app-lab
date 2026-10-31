"""W3-D2：Prometheus 指标注册表与 `/metrics` 端点测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from lab.api.main import create_app
from lab.core.metrics import MetricsRegistry


def test_render_counter_and_histogram() -> None:
    """一次请求应同时产生 counter 和 histogram 的完整样本。"""
    registry = MetricsRegistry()
    registry.observe("GET", "/healthz", "200", 0.02)

    text = registry.render()

    assert "# TYPE llm_gateway_requests_total counter" in text
    assert (
        'llm_gateway_requests_total{method="GET",path="/healthz",status="200"} 1'
        in text
    )
    assert "# TYPE llm_gateway_request_duration_seconds histogram" in text
    assert (
        'llm_gateway_request_duration_seconds_bucket{method="GET",path="/healthz",le="0.01"} 0'
        in text
    )
    assert (
        'llm_gateway_request_duration_seconds_bucket{method="GET",path="/healthz",le="0.025"} 1'
        in text
    )
    assert (
        'llm_gateway_request_duration_seconds_bucket{method="GET",path="/healthz",le="+Inf"} 1'
        in text
    )
    assert (
        'llm_gateway_request_duration_seconds_count{method="GET",path="/healthz"} 1' in text
    )
    assert (
        'llm_gateway_request_duration_seconds_sum{method="GET",path="/healthz"} 0.02' in text
    )


def test_histogram_buckets_are_cumulative() -> None:
    """两个不同耗时应落进正确的累计桶。"""
    registry = MetricsRegistry()
    registry.observe("POST", "/v1/chat/completions", 200, 0.02)
    registry.observe("POST", "/v1/chat/completions", 200, 0.3)

    text = registry.render()

    # 0.02 在 0.025 桶内，0.3 不在；所以 0.025 的累计值是 1。
    assert (
        'le="0.025"} 1' in text
    )
    # 0.3 <= 0.5，因此 0.5 的累计值包含两个请求。
    assert 'le="0.5"} 2' in text
    assert 'le="+Inf"} 2' in text
    assert 'llm_gateway_request_duration_seconds_count{method="POST",path="/v1/chat/completions"} 2' in text


def test_in_flight_gauge_tracks_started_and_finished() -> None:
    """并发 gauge 应随 request_started / finish_request 增减。"""
    registry = MetricsRegistry()
    registry.request_started()
    registry.request_started()

    assert "llm_gateway_in_flight_requests 2" in registry.render()

    registry.finish_request("GET", "/healthz", 200, 0.01)
    assert "llm_gateway_in_flight_requests 1" in registry.render()

    registry.finish_request("GET", "/healthz", 200, 0.01)
    assert "llm_gateway_in_flight_requests 0" in registry.render()


def test_label_values_are_escaped() -> None:
    """label 中的引号、反斜杠、换行必须转义，否则会破坏 exposition 格式。"""
    registry = MetricsRegistry()
    registry.observe("GET", '/x"y\n', "500", 0.001)

    text = registry.render()

    assert 'path="/x\\"y\\n"' in text


def test_metrics_endpoint_records_requests_but_not_scrapes() -> None:
    """业务请求会进指标，`/metrics` 自身的抓取不会污染 QPS。"""
    registry = MetricsRegistry()
    client = TestClient(create_app(metrics=registry))

    client.get("/healthz")
    response = client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    text = response.text
    assert (
        'llm_gateway_requests_total{method="GET",path="/healthz",status="200"} 1'
        in text
    )
    assert 'path="/metrics"' not in text
    assert "llm_gateway_in_flight_requests 0" in text
    assert (
        'llm_gateway_request_duration_seconds_count{method="GET",path="/healthz"} 1' in text
    )


def test_metrics_endpoint_records_404_errors() -> None:
    """错误状态码也要有独立样本，便于算 4xx/5xx 错误率。"""
    registry = MetricsRegistry()
    client = TestClient(create_app(metrics=registry))

    client.get("/does-not-exist")
    text = client.get("/metrics").text

    assert (
        'llm_gateway_requests_total{method="GET",path="/does-not-exist",status="404"} 1'
        in text
    )

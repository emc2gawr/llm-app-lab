"""SearXNG 客户端：参数、解析、错误映射与缓存。"""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from lab.core.config import Settings
from lab.web import searxng
from lab.web.errors import WebNotConfigured, WebSearchFailed, WebUnavailable


def _settings(**overrides: object) -> Settings:
    return Settings.model_validate(
        {"_env_file": None, "web_search_base_url": "http://searxng.test", **overrides}
    )


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)


def test_search_parses_results_and_drops_non_http_urls() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/search"
        assert request.url.params["format"] == "json"
        assert request.url.params["q"] == "python 教程"
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "甲", "url": "https://a.example/1", "content": "<b>摘要</b> 一"},
                    {"title": "坏", "url": "javascript:alert(1)", "content": "x"},
                    {"title": "乙", "url": "https://b.example/2", "content": "摘要二"},
                ]
            },
        )

    searxng.clear_cache()
    report = searxng.search(
        "python 教程", settings=_settings(web_search_limit=2), client=_client(handler)
    )
    assert [item.url for item in report.results] == ["https://a.example/1", "https://b.example/2"]
    assert report.results[0].title == "甲"
    assert report.results[0].snippet == "摘要 一"
    assert report.elapsed_ms >= 0


def test_search_caches_repeat_queries() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            200, json={"results": [{"title": "甲", "url": "https://a.example/1", "content": "x"}]}
        )

    searxng.clear_cache()
    settings = _settings()
    client = _client(handler)
    searxng.search("x", settings=settings, client=client)
    searxng.search("x", settings=settings, client=client)
    assert len(calls) == 1


def test_empty_results_are_not_cached() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"results": [], "unresponsive_engines": []})

    searxng.clear_cache()
    settings = _settings()
    client = _client(handler)
    searxng.search("x", settings=settings, client=client)
    searxng.search("x", settings=settings, client=client)
    assert len(calls) == 2


def test_all_engines_failing_is_reported_not_silently_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [],
                "unresponsive_engines": [["google", "HTTP error 403"], ["bing", "timeout"]],
            },
        )

    searxng.clear_cache()
    with pytest.raises(WebSearchFailed, match="搜索引擎暂不可用"):
        searxng.search("x", settings=_settings(), client=_client(handler))


def test_search_without_base_url_raises_not_configured() -> None:
    with pytest.raises(WebNotConfigured):
        searxng.search("x", settings=_settings(web_search_base_url=""))


def test_search_403_mentions_json_format() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={})

    searxng.clear_cache()
    with pytest.raises(WebSearchFailed, match="settings.yml"):
        searxng.search("x", settings=_settings(), client=_client(handler))


def test_search_network_error_is_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    searxng.clear_cache()
    with pytest.raises(WebUnavailable):
        searxng.search("x", settings=_settings(), client=_client(handler))

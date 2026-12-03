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


def test_broken_absolute_urls_are_dropped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "坏", "url": "http:///url?opi=abc", "content": "x"},
                    {"title": "坏2", "url": "https:///path", "content": "x"},
                    {"title": "好", "url": "https://a.example/1", "content": "x"},
                ]
            },
        )

    searxng.clear_cache()
    report = searxng.search("x", settings=_settings(), client=_client(handler))
    assert [item.url for item in report.results] == ["https://a.example/1"]


def test_results_are_reranked_by_query_overlap() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "无关的文章", "url": "https://c.example/1", "content": "随便写写"},
                    {
                        "title": "苹果 秋季 发布会 时间确认",
                        "url": "https://a.example/2",
                        "content": "发布会定档",
                    },
                    {
                        "title": "新闻汇总",
                        "url": "https://b.example/3",
                        "content": "苹果发布会传闻整理",
                    },
                ]
            },
        )

    searxng.clear_cache()
    report = searxng.search("苹果 发布会", settings=_settings(), client=_client(handler))
    assert report.results[0].url == "https://a.example/2"
    assert report.results[1].url == "https://b.example/3"
    assert report.results[-1].url == "https://c.example/1"


def test_relevant_result_beyond_the_first_page_cut_is_found() -> None:
    results = [
        {"title": f"无关 {index}", "url": f"https://irrelevant.example/{index}", "content": "填充"}
        for index in range(20)
    ]
    results.append(
        {
            "title": "英伟达 财报 公布",
            "url": "https://nvidia.example/earnings",
            "content": "营收创新高",
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": results})

    searxng.clear_cache()
    report = searxng.search(
        "英伟达 财报", settings=_settings(web_search_limit=2), client=_client(handler)
    )
    assert report.results[0].url == "https://nvidia.example/earnings"
    assert len(report.results) == 2


def test_duplicate_urls_and_same_site_repeats_are_trimmed() -> None:
    results = [
        {"title": "重复", "url": "https://a.example/1", "content": "x"},
        {"title": "重复带片段", "url": "https://a.example/1#frag", "content": "x"},
        {"title": "同站二", "url": "https://a.example/2", "content": "x"},
        {"title": "同站三", "url": "https://a.example/3", "content": "x"},
        {"title": "别的站", "url": "https://b.example/1", "content": "x"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": results})

    searxng.clear_cache()
    report = searxng.search("x", settings=_settings(web_search_limit=3), client=_client(handler))
    urls = [item.url for item in report.results]
    assert len(urls) == len(set(urls))
    assert sum(1 for url in urls if "a.example" in url) == 2

"""网页抓取：SSRF 拦截、重定向逐跳校验、大小与类型上限、正文提取。"""

from __future__ import annotations

import socket
from collections.abc import Callable

import httpx
import pytest

from lab.core.config import Settings
from lab.web import fetch
from lab.web.errors import WebFetchBlocked, WebFetchFailed

_ARTICLE = (
    "<html><head><title>示例页</title></head><body><article>"
    "<h1>标题</h1>"
    "<p>第一段正文，讲的是检索增强生成的工程细节与常见坑。</p>"
    "<p>第二段正文，继续展开上下文预算、切片与重排的关系，内容足够长。</p>"
    "<p>第三段正文，给出结论与下一步建议，避免提取器把它判定成噪声。</p>"
    "</article></body></html>"
)


def _settings(**overrides: object) -> Settings:
    return Settings.model_validate({"_env_file": None, "web_fetch_max_chars": 5000, **overrides})


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    def getaddrinfo(host: str, port: int, *args: object, **kwargs: object) -> list[object]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


def test_fetch_html_to_markdown() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/html; charset=utf-8"}, text=_ARTICLE
        )

    result = fetch.fetch_markdown(
        "https://example.com/a", settings=_settings(), client=_client(handler)
    )
    assert result.title == "示例页"
    assert "第一段正文" in result.markdown
    assert not result.truncated


def test_fetch_blocks_private_address(monkeypatch: pytest.MonkeyPatch) -> None:
    def getaddrinfo(host: str, port: int, *args: object, **kwargs: object) -> list[object]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    with pytest.raises(WebFetchBlocked, match="内网"):
        fetch.fetch_markdown("https://internal.example/", settings=_settings())


def test_fetch_rechecks_each_redirect_hop(monkeypatch: pytest.MonkeyPatch) -> None:
    hosts = {"example.com": "93.184.216.34", "internal.example": "127.0.0.1"}

    def getaddrinfo(host: str, port: int, *args: object, **kwargs: object) -> list[object]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (hosts[host], port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "example.com":
            return httpx.Response(302, headers={"location": "https://internal.example/secret"})
        return httpx.Response(200, text="不该走到这里")

    with pytest.raises(WebFetchBlocked):
        fetch.fetch_markdown("https://example.com/", settings=_settings(), client=_client(handler))


def test_fetch_rejects_non_http_scheme() -> None:
    with pytest.raises(WebFetchBlocked, match="http"):
        fetch.fetch_markdown("file:///etc/passwd", settings=_settings())


def test_fetch_limits_response_size() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="x" * 10_000)

    result = fetch.fetch_markdown(
        "https://example.com/",
        settings=_settings(web_fetch_max_bytes=1024, web_fetch_max_chars=1000),
        client=_client(handler),
    )
    assert result.truncated
    assert len(result.markdown) <= 1200


def test_fetch_unsupported_content_type() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "image/png"}, content=b"\x89PNG")

    with pytest.raises(WebFetchFailed, match="内容类型"):
        fetch.fetch_markdown("https://example.com/", settings=_settings(), client=_client(handler))


def test_fetch_error_status_is_reported() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    with pytest.raises(WebFetchFailed, match="404"):
        fetch.fetch_markdown("https://example.com/", settings=_settings(), client=_client(handler))


def test_search_result_pages_are_rejected_before_fetching() -> None:
    from lab.web.errors import WebFetchBlocked

    with pytest.raises(WebFetchBlocked, match="搜索结果页"):
        fetch.fetch_markdown("https://www.google.com/search?q=nvidia", settings=_settings())

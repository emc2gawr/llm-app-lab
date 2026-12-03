"""SearXNG 搜索客户端：同步实现，供对话线程池与 agent 工具各自包装调用。"""

from __future__ import annotations

import html
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock

import httpx

from lab.core.config import Settings
from lab.web.errors import WebNotConfigured, WebSearchFailed, WebUnavailable

_USER_AGENT = "llm-app-lab/0.4 (+local searxng)"
_CACHE_TTL_S = 300.0
_CACHE_MAX_ENTRIES = 128
_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class WebResult:
    """一条搜索结果。"""

    title: str
    url: str
    snippet: str


@dataclass(frozen=True, slots=True)
class WebSearchReport:
    """一次搜索的结果；`failed_engines` 记录超时/被限流的引擎，空结果时用来区分原因。"""

    query: str
    results: tuple[WebResult, ...]
    elapsed_ms: int
    failed_engines: tuple[str, ...] = ()


_CACHE: OrderedDict[tuple[str, str, int, str], tuple[float, WebSearchReport]] = OrderedDict()
_LOCK = Lock()


def _clean(text: str) -> str:
    return _SPACE.sub(" ", html.unescape(_TAG.sub(" ", text))).strip()


def _failed_engines(payload: dict[str, object]) -> tuple[str, ...]:
    raw = payload.get("unresponsive_engines")
    items = raw if isinstance(raw, list) else []
    return tuple(str(item[0]) for item in items if isinstance(item, list) and item)


def _parse(payload: dict[str, object], query: str, limit: int, elapsed_ms: int) -> WebSearchReport:
    raw = payload.get("results")
    items = raw if isinstance(raw, list) else []
    results: list[WebResult] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        results.append(
            WebResult(
                title=_clean(str(item.get("title") or url)),
                url=url,
                snippet=_clean(str(item.get("content") or "")),
            )
        )
        if len(results) >= limit:
            break
    return WebSearchReport(
        query=query,
        results=tuple(results),
        elapsed_ms=elapsed_ms,
        failed_engines=_failed_engines(payload),
    )


def _cached(key: tuple[str, str, int, str]) -> WebSearchReport | None:
    with _LOCK:
        entry = _CACHE.get(key)
        if entry is None:
            return None
        expires_at, report = entry
        if expires_at <= time.monotonic():
            _CACHE.pop(key, None)
            return None
        _CACHE.move_to_end(key)
        return report


def _store(key: tuple[str, str, int, str], report: WebSearchReport) -> None:
    with _LOCK:
        _CACHE[key] = (time.monotonic() + _CACHE_TTL_S, report)
        _CACHE.move_to_end(key)
        while len(_CACHE) > _CACHE_MAX_ENTRIES:
            _CACHE.popitem(last=False)


def clear_cache() -> None:
    """测试用：清掉进程内缓存。"""
    with _LOCK:
        _CACHE.clear()


def search(
    query: str,
    *,
    settings: Settings,
    limit: int | None = None,
    language: str | None = None,
    client: httpx.Client | None = None,
) -> WebSearchReport:
    """查 SearXNG 的 JSON 接口；结果缓存 5 分钟，重复提问不会再打上游。"""
    base_url = settings.web_search_base_url.strip()
    if not base_url:
        raise WebNotConfigured("没有配置 WEB_SEARCH_BASE_URL，先在 .env 里填本机 SearXNG 地址")
    limit = max(1, min(limit if limit is not None else settings.web_search_limit, 20))
    language = (language or settings.web_search_language).strip()
    key = (base_url, query, limit, language)
    cached = _cached(key)
    if cached is not None:
        return cached

    params: dict[str, str] = {
        "q": query,
        "format": "json",
        "safesearch": "0",
        "categories": "general",
        "pageno": "1",
    }
    if language:
        params["language"] = language
    started = time.monotonic()
    own_client = client is None
    http = client or httpx.Client(
        timeout=settings.web_search_timeout_s,
        trust_env=False,
        headers={"User-Agent": _USER_AGENT},
    )
    try:
        response = http.get(f"{base_url.rstrip('/')}/search", params=params)
    except httpx.TimeoutException as exc:
        raise WebUnavailable("SearXNG 响应超时，检查服务是否在跑、网络是否通") from exc
    except httpx.HTTPError as exc:
        raise WebUnavailable(f"连不上 SearXNG：{exc.__class__.__name__}") from exc
    finally:
        if own_client:
            http.close()

    elapsed_ms = int((time.monotonic() - started) * 1000)
    if response.status_code == 403:
        raise WebSearchFailed(
            "SearXNG 拒绝了 JSON 格式：在 settings.yml 的 search.formats 里加上 json 再重启"
        )
    if response.status_code != 200:
        raise WebSearchFailed(f"SearXNG 返回 HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise WebSearchFailed("SearXNG 返回的不是 JSON，检查 format=json 是否被代理改写") from exc
    if not isinstance(payload, dict):
        raise WebSearchFailed("SearXNG 返回结构异常")
    report = _parse(payload, query, limit, elapsed_ms)
    if report.results:
        _store(key, report)
        return report
    if report.failed_engines:
        raise WebSearchFailed(
            "搜索引擎暂不可用（"
            + "、".join(report.failed_engines[:3])
            + " 超时或被限流），稍后重试或换个关键词"
        )
    return report

"""SearXNG 搜索客户端：同步实现，供对话线程池与 agent 工具各自包装调用。"""

from __future__ import annotations

import html
import re
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from threading import Lock

import httpx

from lab.core.config import Settings
from lab.web.errors import WebNotConfigured, WebSearchFailed, WebUnavailable

_USER_AGENT = "llm-app-lab/0.4 (+local searxng)"
_CACHE_TTL_S = 300.0
_CACHE_MAX_ENTRIES = 128
_TAG = re.compile(r"<[^>]+>")
_URL_HOST = re.compile(r"^https?://([^/?#]+)", re.IGNORECASE)
_ASCII_WORD = re.compile(r"[a-z0-9][a-z0-9._+-]*")
_MAX_PER_HOST = 2
_MAX_CANDIDATES = 60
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


def _host(url: str) -> str:
    """取 URL 的主机名；`http:///url?...` 这种没有主机名的返回空串。"""
    match = _URL_HOST.match(url)
    if match is None:
        return ""
    host = match.group(1).rsplit("@", 1)[-1].split(":", 1)[0].lower()
    host = host.removeprefix("www.")
    return host if "." in host else ""


def _query_terms(query: str) -> frozenset[str]:
    """查询的匹配单元：英文按单词，中文按 bigram。"""
    terms = {word for word in _ASCII_WORD.findall(query.lower()) if len(word) >= 2}
    run = ""
    for char in query:
        if 0x4E00 <= ord(char) <= 0x9FFF:
            run += char
            continue
        if len(run) > 1:
            terms.update(run[index : index + 2] for index in range(len(run) - 1))
        elif run:
            terms.add(run)
        run = ""
    if len(run) > 1:
        terms.update(run[index : index + 2] for index in range(len(run) - 1))
    elif run:
        terms.add(run)
    return frozenset(terms)


def _score(terms: frozenset[str], title: str, snippet: str) -> float:
    if not terms:
        return 0.0
    title_hits = sum(1 for term in terms if term in title.lower())
    snippet_hits = sum(1 for term in terms if term in snippet.lower())
    return (title_hits * 3 + snippet_hits) / len(terms)


def _rank(results: Sequence[WebResult], query: str, limit: int) -> tuple[WebResult, ...]:
    """按查询词命中度重排，去重并限制同站点条数；完全无关的只在不够时才补位。"""
    terms = _query_terms(query)
    scored: list[tuple[int, WebResult, float]] = []
    seen: set[str] = set()
    for index, result in enumerate(results):
        url_key = result.url.split("#", 1)[0].rstrip("/").lower()
        if url_key in seen:
            continue
        seen.add(url_key)
        scored.append((index, result, _score(terms, result.title, result.snippet)))
    scored.sort(key=lambda item: (-item[2], item[0]))
    relevant = [item for item in scored if item[2] > 0]
    pool = relevant if len(relevant) >= limit else scored
    picked: list[WebResult] = []
    per_host: dict[str, int] = {}
    skipped: list[WebResult] = []
    for _, result, _ in pool:
        host = _host(result.url)
        if per_host.get(host, 0) >= _MAX_PER_HOST:
            skipped.append(result)
            continue
        per_host[host] = per_host.get(host, 0) + 1
        picked.append(result)
        if len(picked) >= limit:
            return tuple(picked)
    picked.extend(skipped[: limit - len(picked)])
    return tuple(picked[:limit])


def _failed_engines(payload: dict[str, object]) -> tuple[str, ...]:
    raw = payload.get("unresponsive_engines")
    items = raw if isinstance(raw, list) else []
    return tuple(str(item[0]) for item in items if isinstance(item, list) and item)


def _parse(payload: dict[str, object], query: str, elapsed_ms: int) -> WebSearchReport:
    raw = payload.get("results")
    items = raw if isinstance(raw, list) else []
    results: list[WebResult] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        if not _host(url):
            continue
        results.append(
            WebResult(
                title=_clean(str(item.get("title") or url)),
                url=url,
                snippet=_clean(str(item.get("content") or "")),
            )
        )
        if len(results) >= _MAX_CANDIDATES:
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
    report = _parse(payload, query, elapsed_ms)
    report = replace(report, results=_rank(report.results, query, limit))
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

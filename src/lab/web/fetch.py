"""把网页抓成 Markdown：先做 SSRF 校验，再限大小与内容类型，最后交给 trafilatura 提正文。"""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from lab.core.config import Settings
from lab.web.errors import WebFetchBlocked, WebFetchFailed

_USER_AGENT = "llm-app-lab/0.4 (+local web-fetch)"
_MAX_REDIRECTS = 3
_TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain", "application/pdf")
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


@dataclass(frozen=True, slots=True)
class FetchResult:
    """一次抓取的结果；`truncated` 表示正文或响应的字节数撞到了上限。"""

    url: str
    title: str
    markdown: str
    bytes_read: int
    truncated: bool


def _forbidden(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def _assert_allowed(url: str) -> str:
    """校验协议、主机名与解析出的每一个地址；返回规范化后的 URL。"""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise WebFetchBlocked("只支持 http/https 地址")
    host = parts.hostname
    if not host:
        raise WebFetchBlocked("地址里没有主机名")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise WebFetchBlocked(f"域名解析失败：{host}") from exc
    addresses = sorted({str(info[4][0]) for info in infos})
    if not addresses:
        raise WebFetchBlocked(f"域名解析失败：{host}")
    for text in addresses:
        if _forbidden(ipaddress.ip_address(text)):
            raise WebFetchBlocked(f"目标地址 {text} 属于内网或保留地址，拒绝抓取")
    return url


def _read_limited(response: httpx.Response, max_bytes: int) -> tuple[bytes, bool]:
    buffer = bytearray()
    for chunk in response.iter_bytes():
        buffer.extend(chunk)
        if len(buffer) >= max_bytes:
            return bytes(buffer[:max_bytes]), True
    return bytes(buffer), False


def _html_to_markdown(html: str) -> str:
    import trafilatura

    extracted = trafilatura.extract(
        html,
        output_format="markdown",
        include_links=True,
        include_tables=True,
        favor_recall=True,
    )
    if not extracted or not extracted.strip():
        raise WebFetchFailed("页面里没有提取到正文（可能是脚本渲染的页面）")
    return extracted.strip()


def _html_title(html: str) -> str:
    match = _TITLE.search(html[:20_000])
    return re.sub(r"\s+", " ", match.group(1)).strip() if match else ""


def _pdf_text(body: bytes) -> str:
    import pymupdf

    try:
        document = pymupdf.open(stream=body, filetype="pdf")
    except Exception as exc:  # pymupdf 对坏文件抛的异常类型不固定
        raise WebFetchFailed("PDF 打不开，可能已损坏或需要密码") from exc
    try:
        return "\n\n".join(
            document.load_page(index).get_text("text") for index in range(document.page_count)
        )
    finally:
        document.close()


def fetch_markdown(
    url: str,
    *,
    settings: Settings,
    client: httpx.Client | None = None,
) -> FetchResult:
    """抓取一个 URL 并提取正文；每一跳重定向都重新做 SSRF 校验。"""
    max_bytes = settings.web_fetch_max_bytes
    own_client = client is None
    http = client or httpx.Client(
        timeout=settings.web_fetch_timeout_s,
        trust_env=False,
        follow_redirects=False,
        headers={"User-Agent": _USER_AGENT},
    )
    current = url
    truncated = False
    content_type = ""
    body = b""
    try:
        for _ in range(_MAX_REDIRECTS + 1):
            _assert_allowed(current)
            with http.stream("GET", current) as response:
                if response.status_code in _REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if not location:
                        raise WebFetchFailed(f"重定向没有 Location：HTTP {response.status_code}")
                    current = urljoin(current, location)
                    continue
                if response.status_code >= 400:
                    raise WebFetchFailed(f"抓取失败：HTTP {response.status_code}")
                content_type = (
                    response.headers.get("content-type", "").split(";")[0].strip().lower()
                )
                if content_type and content_type not in _TEXT_TYPES:
                    raise WebFetchFailed(f"不支持的内容类型：{content_type}")
                body, truncated = _read_limited(response, max_bytes)
                break
        else:
            raise WebFetchBlocked("重定向次数过多")
    except httpx.TimeoutException as exc:
        raise WebFetchFailed("抓取超时，站点太慢或地址不可达") from exc
    except httpx.HTTPError as exc:
        raise WebFetchFailed(f"抓取失败：{exc.__class__.__name__}") from exc
    finally:
        if own_client:
            http.close()

    title = ""
    if content_type == "application/pdf":
        markdown = _pdf_text(body)
        title = "PDF 文档"
    else:
        text = body.decode("utf-8", errors="replace")
        if content_type == "text/plain":
            markdown = text.strip()
        else:
            markdown = _html_to_markdown(text)
            title = _html_title(text)

    limit = settings.web_fetch_max_chars
    if len(markdown) > limit:
        markdown = f"{markdown[:limit]}\n\n[正文过长，已截断到前 {limit} 字符]"
        truncated = True
    if not markdown:
        raise WebFetchFailed("正文是空的")
    return FetchResult(
        url=current,
        title=title,
        markdown=markdown,
        bytes_read=len(body),
        truncated=truncated,
    )

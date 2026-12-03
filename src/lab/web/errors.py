"""网页能力的错误类型：每条都带「下一步怎么办」，方便直接透给前端和工具结果。"""

from __future__ import annotations


class WebError(RuntimeError):
    """网页能力的基础异常。"""


class WebNotConfigured(WebError):
    """没有配置 `WEB_SEARCH_BASE_URL`。"""


class WebUnavailable(WebError):
    """SearXNG 连不上（端口没起、地址写错、超时）。"""


class WebSearchFailed(WebError):
    """SearXNG 返回了错误（JSON 未启用、引擎全挂、解析失败）。"""


class WebFetchBlocked(WebError):
    """目标地址不允许抓取：非 http(s)、内网/回环地址、重定向到内网、超大响应。"""


class WebFetchFailed(WebError):
    """抓取成功但正文提取失败（PDF 坏文件、HTML 里没有正文）。"""

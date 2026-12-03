"""网页能力：SearXNG 搜索与按需抓取正文。"""

from lab.web.fetch import FetchResult, fetch_markdown
from lab.web.searxng import WebResult, WebSearchReport, search

__all__ = ["FetchResult", "WebResult", "WebSearchReport", "fetch_markdown", "search"]

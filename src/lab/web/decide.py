"""联网决策：判断这次要搜网页、读链接，还是直接回答。

决策失败不阻断回答，按消息形态兜底；调用方只在 action 非 none 时才联网。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from json_repair import loads as repair_json_loads

from lab.core.client import LLMClient

Action = Literal["none", "search", "fetch"]

_ACTIONS = ("none", "search", "fetch")
_URL_RE = re.compile(r"https?://[^\s<>\"'）)]+")
_DECISION_PROMPT = (
    "判断回答最后一条用户消息是否需要联网，只输出 JSON，不要解释：\n"
    '- 消息里有 http/https 链接、且问题是想了解这个链接的内容 → {"action":"fetch","url":"<链接>"}\n'
    '- 需要最新消息、价格、版本号、实时数据等外部信息 → {"action":"search","query":"<简短搜索词>"}\n'
    '- 常识、解释概念、写作、代码、闲聊，能直接回答 → {"action":"none"}\n'
    "query 写关键词而不是整句指令；除了 JSON 不要输出任何字符。"
)


@dataclass(frozen=True)
class WebAction:
    """一次联网决策：none 不联网，search 搜关键词，fetch 读某个链接。"""

    action: Action
    query: str = ""
    url: str = ""


def last_user_text(messages: list[dict[str, Any]]) -> str:
    """最后一条有文字的用户消息；只看字符串内容。"""
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
    return ""


def find_url(text: str) -> str:
    """消息里的第一个 http(s) 链接。"""
    match = _URL_RE.search(text)
    return match.group(0) if match else ""


def _parse(raw: str) -> WebAction | None:
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = repair_json_loads(raw[start : end + 1])
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    action = str(data.get("action") or "").strip().lower()
    if action not in _ACTIONS:
        return None
    query = str(data.get("query") or "").strip()[:80]
    url = str(data.get("url") or "").strip()
    if action == "fetch":
        return WebAction("fetch", url=url) if url.startswith(("http://", "https://")) else None
    if action == "search":
        return WebAction("search", query=query) if query else None
    return WebAction("none")


def _fallback(messages: list[dict[str, Any]]) -> WebAction:
    """决策不可用时按消息形态兜底：有链接先读链接，否则当搜索词。"""
    text = last_user_text(messages)
    url = find_url(text)
    if url:
        return WebAction("fetch", url=url)
    query = text.split("。")[0].strip()[:80]
    return WebAction("search", query=query) if query else WebAction("none")


def decide(messages: list[dict[str, Any]], *, client: LLMClient) -> WebAction:
    """让模型判断要不要联网；调用失败或回复看不懂时回退到规则判断。"""
    text = last_user_text(messages)
    if not text:
        return WebAction("none")
    try:
        response = client.complete(
            [
                {"role": "system", "content": _DECISION_PROMPT},
                {"role": "user", "content": text[:2000]},
            ],
            temperature=0.0,
            max_tokens=96,
            thinking=False,
        )
    except Exception:
        return _fallback(messages)
    parsed = _parse(response.content or "")
    return parsed if parsed is not None else _fallback(messages)

"""联网决策：判断这一轮还要不要联网、搜关键词还是读链接。

决策失败不阻断回答，按消息形态兜底；调用方只在 action 非 none 时才联网。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from json_repair import loads as repair_json_loads

from lab.core.client import LLMClient

Action = Literal["none", "search", "fetch"]

_ACTIONS = ("none", "search", "fetch")
_URL_RE = re.compile(r"https?://[^\s<>\"'）)]+")
_DECISION_PROMPT = (
    "判断回答最后一条用户消息是否还需要联网，只输出 JSON，不要解释：\n"
    '你有两个动作：{"action":"search","query":"<简短搜索词>"} 搜网页；'
    '{"action":"fetch","url":"<链接>"} 读某个链接的正文。\n'
    "- 用户明确让你查、搜、找最新消息 → search，别凭记忆答\n"
    "- 需要最新消息、价格、版本号、实时数据等外部信息 → search\n"
    "- 搜到的摘要不足以回答、要看正文 → fetch 一条最相关的链接；"
    "url 只能从「已经联网拿到」里列出的链接或用户消息里的链接中选，不要编造\n"
    '- 两篇正文都得看才能回答时，用 {"action":"fetch","urls":["<链接1>","<链接2>"]} '
    "一次读两条，最多两条，其余情况只读一条\n"
    "- 用户给了具体链接、问的就是这个链接 → fetch\n"
    "- 已有资料够用、或常识/写作/代码/闲聊能直接回答 → none\n"
    "先用一两句话想清楚还缺什么，再给结论；query 写关键词而不是整句指令；"
    "不要重复已经搜过的词，不要重复读同一个链接；资料够用就输出 none；"
    "除了 JSON 不要输出任何字符。"
)


@dataclass(frozen=True)
class WebAction:
    """一次联网决策：none 不联网，search 搜关键词，fetch 读某个链接。"""

    action: Action
    query: str = ""
    url: str = ""
    urls: tuple[str, ...] = ()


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
        raw_urls = data.get("urls")
        urls: list[str] = []
        for item in raw_urls if isinstance(raw_urls, list) else ():
            candidate = str(item).strip()
            if candidate.startswith(("http://", "https://")):
                urls.append(candidate)
            if len(urls) == 2:
                break
        if urls:
            return WebAction("fetch", url=urls[0], urls=tuple(urls))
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


def _decision_input(
    messages: list[dict[str, Any]], *, gathered: Sequence[str], remaining: int
) -> str:
    """发给决策模型的内容：用户问题 + 已经拿到的联网结果摘要。"""
    content = last_user_text(messages)[:1500]
    if gathered:
        lines = "\n".join(gathered[-4:])
        content += (
            f"\n\n已经联网拿到（下面列出的链接可以直接 fetch 读正文；不要重复这些）：\n{lines}"
            f"\n\n最多还能联网 {max(0, remaining - 1)} 次"
        )
    return content


def decide(
    messages: list[dict[str, Any]],
    *,
    client: LLMClient,
    gathered: Sequence[str] = (),
    remaining: int = 3,
    on_reasoning: Callable[[str], None] | None = None,
) -> WebAction:
    """让模型判断还要不要联网；给了 `on_reasoning` 就开思考并逐段回调。

    调用失败或回复看不懂时回退到规则判断。
    """
    text = last_user_text(messages)
    if not text:
        return WebAction("none")
    chat = [
        {"role": "system", "content": _DECISION_PROMPT},
        {
            "role": "user",
            "content": _decision_input(messages, gathered=gathered, remaining=remaining),
        },
    ]
    if on_reasoning is None:
        try:
            response = client.complete(chat, temperature=0.0, max_tokens=96, thinking=False)
        except Exception:
            return _fallback(messages)
        parsed = _parse(response.content or "")
        return parsed if parsed is not None else _fallback(messages)
    pieces: list[str] = []
    try:
        for piece in client.stream(chat, temperature=0.0, max_tokens=1024, thinking=True):
            # 上游把思考增量挂在 `StreamPiece.reasoning` 上，但 `stream()` 的静态类型是 `Iterator[str]`。
            reasoning = getattr(piece, "reasoning", "")
            if reasoning:
                on_reasoning(reasoning)
            if piece:
                pieces.append(str(piece))
    except Exception:
        return _fallback(messages)
    parsed = _parse("".join(pieces))
    return parsed if parsed is not None else _fallback(messages)

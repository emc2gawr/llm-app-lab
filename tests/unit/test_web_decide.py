"""联网决策：模型回 JSON 的解析、坏回复与调用失败的兜底。"""

from __future__ import annotations

from typing import Any, cast

from lab.core.client import LLMClient
from lab.core.cost import Usage
from lab.providers.base import LLMResponse
from lab.web.decide import WebAction, decide


class _FakeClient:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls = 0

    def complete(self, prompt: Any, **kwargs: Any) -> LLMResponse:
        self.calls += 1
        return LLMResponse(
            content=self.reply,
            model="deepseek-flash",
            provider="deepseek",
            usage=Usage(prompt_tokens=5, completion_tokens=5),
        )


class _CapturingClient(_FakeClient):
    """记住每次决策请求的 prompt，用来断言喂给模型的链接清单。"""

    def __init__(self, reply: str) -> None:
        super().__init__(reply)
        self.prompts: list[list[dict[str, Any]]] = []

    def complete(self, prompt: Any, **kwargs: Any) -> LLMResponse:
        self.prompts.append([dict(message) for message in prompt])
        return super().complete(prompt, **kwargs)


class _BoomClient:
    def complete(self, prompt: Any, **kwargs: Any) -> LLMResponse:
        raise RuntimeError("上游不可用")


def _messages(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": text}]


def test_model_can_choose_none() -> None:
    client = _FakeClient('{"action": "none"}')
    assert decide(_messages("解释一下什么是熵"), client=cast(LLMClient, client)) == WebAction(
        "none"
    )


def test_model_can_choose_search_with_query() -> None:
    client = _FakeClient('{"action": "search", "query": "2026 诺贝尔物理学奖"}')
    action = decide(
        _messages("查一下 2026 年诺贝尔物理学奖得主，一句话回答"), client=cast(LLMClient, client)
    )
    assert action == WebAction("search", query="2026 诺贝尔物理学奖")


def test_model_can_choose_fetch() -> None:
    client = _FakeClient('{"action": "fetch", "url": "https://prts.wiki/w/x"}')
    action = decide(_messages("https://prts.wiki/w/x 这是什么网页"), client=cast(LLMClient, client))
    assert action == WebAction("fetch", url="https://prts.wiki/w/x")


def test_markdown_fence_and_prose_are_tolerated() -> None:
    client = _FakeClient('好的：\n```json\n{"action":"none"}\n```')
    assert decide(_messages("你好"), client=cast(LLMClient, client)) == WebAction("none")


def test_bad_reply_falls_back_to_fetch_when_a_link_is_present() -> None:
    client = _FakeClient("我不知道该不该搜")
    action = decide(_messages("https://example.com/a 讲了什么"), client=cast(LLMClient, client))
    assert action == WebAction("fetch", url="https://example.com/a")


def test_bad_reply_falls_back_to_search_otherwise() -> None:
    client = _FakeClient("我不知道该不该搜")
    action = decide(_messages("今天有什么新闻？顺便说下"), client=cast(LLMClient, client))
    assert action.action == "search"
    assert action.query


def test_client_failure_falls_back_instead_of_raising() -> None:
    action = decide(_messages("今天有什么新闻"), client=cast(LLMClient, _BoomClient()))
    assert action.action == "search"


def test_empty_messages_never_search() -> None:
    client = _FakeClient('{"action": "search", "query": "x"}')
    assert decide([], client=cast(LLMClient, client)) == WebAction("none")
    assert client.calls == 0


def test_model_can_ask_for_two_links_at_once() -> None:
    client = _FakeClient(
        '{"action": "fetch", "urls": ["https://a.example/1", "https://b.example/2"]}'
    )
    action = decide(_messages("读这两篇"), client=cast(LLMClient, client))
    assert action.action == "fetch"
    assert action.url == "https://a.example/1"
    assert action.urls == ("https://a.example/1", "https://b.example/2")


def test_extra_or_invalid_urls_are_dropped() -> None:
    client = _FakeClient(
        '{"action": "fetch", "urls": ["ftp://x", "https://a.example/1", 2, '
        ' "https://b.example/2", "https://c.example/3"]}'
    )
    action = decide(_messages("读这几篇"), client=cast(LLMClient, client))
    assert action.urls == ("https://a.example/1", "https://b.example/2")


def test_decision_input_lists_links_the_model_may_fetch() -> None:
    client = _CapturingClient('{"action": "fetch", "url": "https://a.example/1"}')
    action = decide(
        _messages("英伟达今天有什么新闻"),
        client=cast(LLMClient, client),
        gathered=["搜索「英伟达 新闻」：\n- 甲 | https://a.example/1 | 摘要一"],
    )
    assert action == WebAction("fetch", url="https://a.example/1")
    assert "fetch" in str(client.prompts[0][0]["content"])
    assert "https://a.example/1" in str(client.prompts[0][1]["content"])

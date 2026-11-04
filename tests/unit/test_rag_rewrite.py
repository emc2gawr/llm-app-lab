"""W5-D1/D5：意图分流与指代改写（假客户端，不发请求）。"""

from __future__ import annotations

from typing import Any

import pytest

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.providers.base import LLMResponse
from lab.rag.conversation import DialogueTurn
from lab.rag.rewrite import (
    MAX_REWRITTEN_CHARS,
    classify_intent,
    needs_rewrite,
    rewrite_question,
)

_LLM = "deepseek-flash"


def _settings(**overrides: Any) -> Settings:
    """显式给全可选凭据，保证不读开发机上的 `.env`。"""
    base: dict[str, Any] = {
        "LLM_API_KEY": "sk-test-hermetic",
        "EMBEDDING_API_KEY": None,
        "OCR_API_KEY": None,
        "RERANK_API_KEY": None,
    }
    base.update(overrides)
    return Settings.model_validate(base)


def _turn(index: int) -> DialogueTurn:
    return DialogueTurn(
        question=f"问题{index}",
        answer=f"回答{index}",
        citations=[],
        turn_index=index,
    )


class _FakeClient:
    def __init__(self, content: str = "改写后的问题", *, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._content = content
        self._error = error

    def complete(
        self, messages: Any, *, temperature: float, max_tokens: int | None = None
    ) -> LLMResponse:
        self.calls.append({"temperature": temperature, "max_tokens": max_tokens})
        if self._error is not None:
            raise self._error
        return LLMResponse(
            content=self._content,
            model=_LLM,
            provider="deepseek",
            usage=Usage(prompt_tokens=40, completion_tokens=8),
            cost_usd=0.00001,
            latency_ms=120,
        )


@pytest.mark.parametrize(
    "question",
    ["你好", "您好！", "hello", "谢谢", "在吗？", "早上好"],
)
def test_classify_intent_detects_chitchat(question: str) -> None:
    assert classify_intent(question) == "chat"


@pytest.mark.parametrize(
    "question",
    ["央行怎么看待流动性投放", "注意力机制解决了什么问题", "你好，请问货币政策框架是什么"],
)
def test_classify_intent_treats_questions_as_knowledge(question: str) -> None:
    assert classify_intent(question) == "knowledge"


def test_needs_rewrite_requires_history() -> None:
    assert needs_rewrite("那第二点呢", []) is False


def test_needs_rewrite_detects_reference_words() -> None:
    assert needs_rewrite("它的缴存比例是多少", [_turn(0)]) is True


def test_needs_rewrite_detects_short_followups() -> None:
    assert needs_rewrite("为什么", [_turn(0)]) is True


def test_needs_rewrite_skips_self_contained_questions() -> None:
    assert needs_rewrite("央行 2026 年第二季度的货币政策操作框架是什么", [_turn(0)]) is False


async def test_rewrite_skips_without_history() -> None:
    client = _FakeClient()

    outcome = await rewrite_question("那第二点呢", [], client=client, settings=_settings())

    assert outcome.applied is False
    assert outcome.rewritten == "那第二点呢"
    assert outcome.reason is not None and "没有历史" in outcome.reason
    assert client.calls == []


async def test_rewrite_skips_when_disabled() -> None:
    client = _FakeClient()

    outcome = await rewrite_question(
        "那第二点呢", [_turn(0)], client=client, settings=_settings(REWRITE_ENABLED=False)
    )

    assert outcome.applied is False
    assert outcome.reason is not None and "REWRITE_ENABLED" in outcome.reason
    assert client.calls == []


async def test_rewrite_skips_self_contained_question() -> None:
    client = _FakeClient()

    outcome = await rewrite_question(
        "央行 2026 年第二季度的货币政策操作框架是什么",
        [_turn(0)],
        client=client,
        settings=_settings(),
    )

    assert outcome.applied is False
    assert outcome.reason is not None and "不需要改写" in outcome.reason
    assert client.calls == []


async def test_rewrite_applies_cleaned_question() -> None:
    client = _FakeClient("改写后：货币政策操作里的第二点是什么")

    outcome = await rewrite_question("那第二点呢", [_turn(0)], client=client, settings=_settings())

    assert outcome.applied is True
    assert outcome.rewritten == "货币政策操作里的第二点是什么"
    assert outcome.reason is None
    assert outcome.tokens == 48
    assert client.calls[0]["temperature"] == 0.0
    assert client.calls[0]["max_tokens"] == 120


async def test_rewrite_degrades_on_client_error() -> None:
    client = _FakeClient(error=RuntimeError("boom"))

    outcome = await rewrite_question("那第二点呢", [_turn(0)], client=client, settings=_settings())

    assert outcome.applied is False
    assert outcome.rewritten == "那第二点呢"
    assert outcome.reason is not None and "改写失败" in outcome.reason


async def test_rewrite_degrades_on_empty_output() -> None:
    client = _FakeClient("   ")

    outcome = await rewrite_question("那第二点呢", [_turn(0)], client=client, settings=_settings())

    assert outcome.applied is False
    assert outcome.reason is not None and "为空" in outcome.reason


async def test_rewrite_degrades_on_too_long_output() -> None:
    client = _FakeClient("很长的解释" * MAX_REWRITTEN_CHARS)

    outcome = await rewrite_question("那第二点呢", [_turn(0)], client=client, settings=_settings())

    assert outcome.applied is False
    assert outcome.reason is not None and "过长" in outcome.reason


async def test_rewrite_flags_unchanged_output() -> None:
    client = _FakeClient("那第二点呢")

    outcome = await rewrite_question("那第二点呢", [_turn(0)], client=client, settings=_settings())

    assert outcome.applied is False
    assert outcome.reason is not None and "相同" in outcome.reason

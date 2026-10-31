"""W1-D5：LLMClient 测试（离线，用 stub provider）。"""

from __future__ import annotations

from typing import Any

import pytest

from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import ProviderTimeoutError
from lab.core.retry import RetryPolicy
from lab.core.router import CooldownRegistry, Deployment
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse


def _settings() -> Settings:
    return Settings.model_validate({"LLM_API_KEY": "sk-test"})


class _StubProvider(BaseProvider):
    name = "stub"

    def __init__(
        self,
        name: str,
        *,
        content: str = "ok",
        cost_usd: float = 0.001,
        error: Exception | None = None,
    ) -> None:
        super().__init__(_settings())
        self.name = name
        self.calls = 0
        self.last_request: LLMRequest | None = None
        self._content = content
        self._cost = cost_usd
        self._error = error

    def complete(self, req: LLMRequest) -> LLMResponse:
        self.calls += 1
        self.last_request = req
        if self._error is not None:
            raise self._error
        return LLMResponse(
            content=self._content,
            model=req.model,
            provider=self.name,
            usage=Usage(prompt_tokens=1, completion_tokens=1),
            cost_usd=self._cost,
        )

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        return "https://stub.local", {}, {}

    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        raise NotImplementedError


MODEL = "deepseek/deepseek-flash"


def test_complete_wraps_string_prompt_and_accumulates_cost() -> None:
    provider = _StubProvider("p", content="回答", cost_usd=0.001)
    client = LLMClient([Deployment(provider, MODEL)], settings=_settings())

    first = client.complete("你好")
    second = client.complete("再来一次")

    assert first.content == "回答"
    assert second.content == "回答"
    assert client.call_count == 2
    assert client.total_cost_usd == pytest.approx(0.002)
    assert provider.last_request is not None
    assert provider.last_request.messages == [{"role": "user", "content": "再来一次"}]


def test_complete_accepts_message_list() -> None:
    provider = _StubProvider("p")
    client = LLMClient([Deployment(provider, MODEL)], settings=_settings())
    messages = [{"role": "system", "content": "你是助手"}, {"role": "user", "content": "hi"}]

    client.complete(messages)

    assert provider.last_request is not None
    assert provider.last_request.messages == messages


def test_client_uses_fallback_chain() -> None:
    bad = _StubProvider("bad", error=ProviderTimeoutError("挂了"))
    good = _StubProvider("good", content="备用回答")
    client = LLMClient(
        [Deployment(bad, MODEL), Deployment(good, MODEL)],
        settings=_settings(),
        policy=RetryPolicy(max_attempts=1, jitter=False),
        cooldown=CooldownRegistry(fail_threshold=10),
    )

    response = client.complete("hi")

    assert response.content == "备用回答"
    assert response.provider == "good"
    assert bad.calls == 1


def test_summary() -> None:
    client = LLMClient([Deployment(_StubProvider("p"), MODEL)], settings=_settings())
    client.complete("hi")
    assert client.summary() == "calls=1 total_cost=$0.001000"


def test_empty_deployments_rejected() -> None:
    with pytest.raises(ValueError, match="deployments"):
        LLMClient([], settings=_settings())

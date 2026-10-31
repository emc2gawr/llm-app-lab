"""W1-D5：重试 / 冷却 / fallback 测试（全部离线）。"""

from __future__ import annotations

from typing import Any

import pytest

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import (
    ProviderConnectionError,
    ProviderError,
    ProviderTimeoutError,
    RateLimitError,
)
from lab.core.retry import RetryPolicy, call_with_retry
from lab.core.router import CooldownRegistry, Deployment, FallbackChain
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse

MODEL = "deepseek/deepseek-flash"


def _settings() -> Settings:
    return Settings.model_validate({"LLM_API_KEY": "sk-test"})


def _request() -> LLMRequest:
    return LLMRequest(messages=[{"role": "user", "content": "hi"}], model=MODEL)


class _ScriptedProvider(BaseProvider):
    """按脚本抛错或成功，用来测重试/fallback，不走网络。"""

    def __init__(
        self,
        name: str,
        *,
        failures: int = 0,
        error: Exception | None = None,
        failure: Exception | None = None,
    ) -> None:
        super().__init__(_settings())
        self.name = name
        self.calls = 0
        self._failures_left = failures
        self._error = error
        self._failure = failure or ProviderTimeoutError("脚本超时")

    def complete(self, req: LLMRequest) -> LLMResponse:
        self.calls += 1
        if self._error is not None:
            raise self._error
        if self._failures_left > 0:
            self._failures_left -= 1
            raise self._failure
        return LLMResponse(
            content=f"{self.name} ok",
            model=req.model,
            provider=self.name,
            usage=Usage(prompt_tokens=1, completion_tokens=1),
        )

    # 抽象方法只是占位，complete 已覆盖
    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        return "https://example.com", {}, {}

    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        raise NotImplementedError


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lab.core.retry.time.sleep", lambda seconds: None)


def test_retry_succeeds_on_third_attempt() -> None:
    provider = _ScriptedProvider("flaky", failures=2)
    result, attempts = call_with_retry(
        lambda: provider.complete(_request()), RetryPolicy(jitter=False)
    )

    assert result.content == "flaky ok"
    assert attempts == 3
    assert provider.calls == 3


def test_retry_exhausted_raises_after_max_attempts() -> None:
    provider = _ScriptedProvider("dead", error=ProviderTimeoutError("超时"))
    with pytest.raises(ProviderTimeoutError):
        call_with_retry(
            lambda: provider.complete(_request()), RetryPolicy(max_attempts=3, jitter=False)
        )
    assert provider.calls == 3


def test_connection_error_is_retried() -> None:
    # SSL EOF / connection reset 这类传输错误，重试通常就能恢复
    provider = _ScriptedProvider(
        "flaky-conn", failures=2, failure=ProviderConnectionError("SSL EOF")
    )
    result, attempts = call_with_retry(
        lambda: provider.complete(_request()), RetryPolicy(jitter=False)
    )
    assert result.content == "flaky-conn ok"
    assert attempts == 3
    assert provider.calls == 3


def test_non_retryable_error_is_not_retried() -> None:
    provider = _ScriptedProvider("bad-key", error=ProviderError("401"))
    with pytest.raises(ProviderError):
        call_with_retry(
            lambda: provider.complete(_request()), RetryPolicy(max_attempts=3, jitter=False)
        )
    assert provider.calls == 1


def test_backoff_is_exponential_without_jitter(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("lab.core.retry.time.sleep", sleeps.append)
    provider = _ScriptedProvider("dead", error=RateLimitError("429"))

    with pytest.raises(RateLimitError):
        call_with_retry(
            lambda: provider.complete(_request()), RetryPolicy(max_attempts=3, jitter=False)
        )

    assert sleeps == [0.5, 1.0]


def test_cooldown_opens_and_recovers() -> None:
    registry = CooldownRegistry(fail_threshold=2, cooldown_s=60.0)

    registry.record_failure("p", now=100.0)
    assert registry.is_available("p", now=100.0)
    registry.record_failure("p", now=101.0)
    assert not registry.is_available("p", now=101.0)
    assert not registry.is_available("p", now=160.0)
    assert registry.is_available("p", now=161.1)

    registry.record_failure("p", now=200.0)
    registry.record_success("p")
    assert registry.is_available("p", now=200.0)


def test_fallback_switches_to_backup() -> None:
    bad = _ScriptedProvider("bad", error=ProviderTimeoutError("挂了"))
    good = _ScriptedProvider("good")
    chain = FallbackChain(
        deployments=[Deployment(bad, MODEL), Deployment(good, MODEL)],
        policy=RetryPolicy(max_attempts=2, jitter=False),
        cooldown=CooldownRegistry(fail_threshold=10),
    )

    response = chain.complete(_request())

    assert response.content == "good ok"
    assert bad.calls == 2  # 自己重试了 2 次
    assert good.calls == 1


def test_cooldown_skips_failed_provider_on_next_call() -> None:
    bad = _ScriptedProvider("bad", error=ProviderTimeoutError("挂了"))
    good = _ScriptedProvider("good")
    chain = FallbackChain(
        deployments=[Deployment(bad, MODEL), Deployment(good, MODEL)],
        policy=RetryPolicy(max_attempts=1, jitter=False),
        cooldown=CooldownRegistry(fail_threshold=1, cooldown_s=60.0),
    )

    chain.complete(_request())
    assert bad.calls == 1
    chain.complete(_request())
    assert bad.calls == 1  # 冷却中，直接跳过
    assert good.calls == 2


def test_all_providers_fail_raises() -> None:
    bad1 = _ScriptedProvider("bad1", error=ProviderTimeoutError("挂了"))
    bad2 = _ScriptedProvider("bad2", error=ProviderTimeoutError("也挂了"))
    chain = FallbackChain(
        deployments=[Deployment(bad1, MODEL), Deployment(bad2, MODEL)],
        policy=RetryPolicy(max_attempts=1, jitter=False),
        cooldown=CooldownRegistry(fail_threshold=10),
    )

    with pytest.raises(ProviderError) as exc_info:
        chain.complete(_request())
    assert "所有 provider 均不可用" in exc_info.value.message

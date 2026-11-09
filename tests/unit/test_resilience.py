"""W3-D1：熔断器单元测试。

全部用注入的 `now` 控制时间，不 sleep、不依赖真实时钟，保证测试稳定。
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import ConcurrencyLimitError, ProviderError
from lab.core.resilience import CircuitBreaker, CircuitState, ConcurrencyLimiter
from lab.core.retry import RetryPolicy
from lab.core.router import Deployment, FallbackChain
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse, UsageCallback
from lab.providers.mock import MockProvider


def test_opens_after_threshold_and_only_one_probe_after_cooldown() -> None:
    """连续失败达到阈值后短路；冷却结束后只放行一个探针。"""
    breaker = CircuitBreaker(failure_threshold=2, recovery_timeout=30.0)

    assert breaker.is_available("p", now=100.0) is True
    breaker.record_failure("p", now=100.0)
    assert breaker.is_available("p", now=101.0) is True
    breaker.record_failure("p", now=101.0)

    # 第二次失败后打开，冷却到 131 秒
    assert breaker.state("p", now=102.0) is CircuitState.OPEN
    assert breaker.is_available("p", now=130.0) is False

    # 冷却结束：第一个请求拿到探针，第二个请求被拒绝
    assert breaker.is_available("p", now=131.0) is True
    assert breaker.state("p", now=131.0) is CircuitState.HALF_OPEN
    assert breaker.is_available("p", now=131.0) is False

    # 探针成功：恢复 CLOSED
    breaker.record_success("p")
    assert breaker.state("p", now=131.0) is CircuitState.CLOSED
    assert breaker.is_available("p", now=131.0) is True


def test_success_resets_consecutive_failure_count() -> None:
    """成功会清零「连续失败」计数，避免偶发失败累积到阈值。"""
    breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=10.0)

    breaker.record_failure("p", now=100.0)
    breaker.record_failure("p", now=101.0)
    breaker.record_success("p")

    breaker.record_failure("p", now=102.0)
    breaker.record_failure("p", now=103.0)

    assert breaker.is_available("p", now=104.0) is True


def test_probe_failure_reopens_for_another_full_cooldown() -> None:
    """半开探针失败后重新打开，冷却时间重新计算。"""
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=10.0)

    breaker.record_failure("p", now=100.0)
    assert breaker.is_available("p", now=109.0) is False

    # 冷却结束，拿到探针；探针又失败 -> 重新打开
    assert breaker.is_available("p", now=110.0) is True
    breaker.record_failure("p", now=110.0)

    assert breaker.state("p", now=110.0) is CircuitState.OPEN
    assert breaker.is_available("p", now=119.0) is False
    assert breaker.is_available("p", now=120.0) is True


def test_snapshot_reports_known_keys() -> None:
    """snapshot 用于排查：能看到每个 key 的当前状态。"""
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=5.0)
    breaker.record_failure("a", now=100.0)
    breaker.record_failure("b", now=100.0)

    assert breaker.snapshot(now=101.0) == {"a": "open", "b": "open"}


def test_rejects_invalid_settings() -> None:
    """参数错误要在构造时暴露，而不是运行到一半才出问题。"""
    with pytest.raises(ValueError):
        CircuitBreaker(failure_threshold=0)
    with pytest.raises(ValueError):
        CircuitBreaker(recovery_timeout=0)


class _ScriptedProvider(BaseProvider):
    """最小 provider：只记录调用次数，可注入异常；不碰网络。"""

    def __init__(self, name: str, *, error: ProviderError | None = None) -> None:
        super().__init__(Settings.model_validate({"LLM_API_KEY": "sk-test"}))
        self.name = name
        self._error = error
        self.calls = 0

    def complete(self, req: LLMRequest) -> LLMResponse:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return LLMResponse(
            content=f"{self.name} ok",
            model=req.model,
            provider=self.name,
            usage=Usage(prompt_tokens=1, completion_tokens=1),
        )

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, object]]:
        raise AssertionError("测试不需要 build_request")

    def parse_response(self, data: dict[str, object], req: LLMRequest) -> LLMResponse:
        raise AssertionError("测试不需要 parse_response")


def test_fallback_chain_opens_breaker_and_skips_open_deployment() -> None:
    """熔断后 FallbackChain 不再打坏 provider，直接切备用。"""
    bad = _ScriptedProvider("bad", error=ProviderError("挂了"))
    good = _ScriptedProvider("good")
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=60.0)
    chain = FallbackChain(
        [Deployment(bad, "bad/model"), Deployment(good, "good/model")],
        policy=RetryPolicy(max_attempts=1, jitter=False),
        cooldown=breaker,
    )
    request = LLMRequest(
        messages=[{"role": "user", "content": "hi"}], model="deepseek/deepseek-flash"
    )

    first = chain.complete(request)
    assert first.content == "good ok"
    assert bad.calls == 1
    assert good.calls == 1

    second = chain.complete(request)
    assert second.content == "good ok"
    assert bad.calls == 1  # 熔断中，直接跳过
    assert good.calls == 2
    assert breaker.state("bad:bad/model") is CircuitState.OPEN


# ---------- W3-D1 模块 3：并发上限 ----------
def test_concurrency_limiter_rejects_when_full_and_recovers() -> None:
    """名额满了要快速失败，而不是无限排队；释放后必须能重新拿到。"""
    limiter = ConcurrencyLimiter(1, acquire_timeout=0)

    limiter.acquire()
    assert limiter.in_flight == 1
    with pytest.raises(ConcurrencyLimitError):
        limiter.acquire()
    assert limiter.in_flight == 1

    limiter.release()
    assert limiter.in_flight == 0
    limiter.acquire()
    limiter.release()
    assert limiter.in_flight == 0


def test_concurrency_limiter_slot_releases_on_exception() -> None:
    """with slot() 必须保证异常路径也释放名额。"""
    limiter = ConcurrencyLimiter(1, acquire_timeout=0)

    with pytest.raises(ValueError):
        with limiter.slot():
            assert limiter.in_flight == 1
            raise ValueError("boom")

    assert limiter.in_flight == 0


def test_fallback_chain_releases_slot_when_all_providers_fail() -> None:
    """整条 fallback 链路失败，也要把并发名额还回去。"""
    bad = _ScriptedProvider("bad", error=ProviderError("挂了"))
    limiter = ConcurrencyLimiter(1, acquire_timeout=0)
    chain = FallbackChain(
        [Deployment(bad, "bad/model")],
        policy=RetryPolicy(max_attempts=1, jitter=False),
        limiter=limiter,
    )
    request = LLMRequest(messages=[{"role": "user", "content": "hi"}], model="bad/model")

    with pytest.raises(ProviderError):
        chain.complete(request)

    assert limiter.in_flight == 0


class _StreamingProvider(BaseProvider):
    """只测并发名额生命周期，不碰网络。"""

    def __init__(self) -> None:
        super().__init__(Settings.model_validate({"LLM_API_KEY": "sk-test"}))
        self.name = "stream"

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, object]]:
        raise AssertionError("测试不需要 build_request")

    def parse_response(self, data: dict[str, object], req: LLMRequest) -> LLMResponse:
        raise AssertionError("测试不需要 parse_response")

    def complete_stream(
        self, req: LLMRequest, *, on_usage: UsageCallback | None = None
    ) -> Iterator[str]:
        yield "第一块"
        yield "第二块"


def test_stream_limiter_releases_when_client_closes_early() -> None:
    """客户端只读一块就断开时，生成器 close 必须释放并发名额。"""
    limiter = ConcurrencyLimiter(1, acquire_timeout=0)
    chain = FallbackChain([Deployment(_StreamingProvider(), "stream/model")], limiter=limiter)
    request = LLMRequest(messages=[{"role": "user", "content": "hi"}], model="stream/model")

    stream = chain.complete_stream(request)
    assert next(stream) == "第一块"
    assert limiter.in_flight == 1

    # Iterator 类型本身不暴露 close；实际拿到的是生成器，运行时一定有。
    close = getattr(stream, "close", None)
    assert close is not None
    close()
    assert limiter.in_flight == 0


# ---------- W3-D1 模块 4：连接/读超时拆分 ----------
def test_settings_split_connect_and_read_timeout() -> None:
    """READ_TIMEOUT_S 优先；没配时回退到旧的 TIMEOUT_S。"""
    legacy = Settings.model_validate({"LLM_API_KEY": "sk-test", "TIMEOUT_S": 12})
    assert legacy.effective_read_timeout_s == 12
    assert legacy.connect_timeout_s == 5

    split = Settings.model_validate(
        {
            "LLM_API_KEY": "sk-test",
            "CONNECT_TIMEOUT_S": 2,
            "READ_TIMEOUT_S": 40,
        }
    )
    assert split.connect_timeout_s == 2
    assert split.effective_read_timeout_s == 40


def test_provider_builds_httpx_timeout_with_split_values() -> None:
    """provider 真的把两个超时传进 httpx，而不是只停在 Settings 里。"""
    settings = Settings.model_validate(
        {
            "LLM_API_KEY": "sk-test",
            "CONNECT_TIMEOUT_S": 2.5,
            "READ_TIMEOUT_S": 45,
        }
    )
    timeout = MockProvider(settings=settings)._http_timeout()

    assert timeout.connect == 2.5
    assert timeout.read == 45

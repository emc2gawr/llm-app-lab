"""W1-D5：LLMClient 测试（离线，用 stub provider）。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import (
    ContextBudgetExceeded,
    ContextWindowExceeded,
    NoModelConfiguredError,
    ProviderTimeoutError,
    UnknownModelError,
)
from lab.core.resilience import CircuitState
from lab.core.retry import RetryPolicy
from lab.core.router import CooldownRegistry, Deployment
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse


def _settings() -> Settings:
    return Settings.model_validate({})


def _tiny_budget() -> Settings:
    return _settings().model_copy(update={"model_context_tokens": 100})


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


def test_empty_deployments_allowed_but_no_default_model() -> None:
    """W12：一个模型都没配时客户端要能构造出来（服务得先起来，用户才进得去设置页）。

    「没有默认模型」推迟到真正要用默认模型的那一刻再抛 409，而不是启动就崩。
    """
    client = LLMClient([], settings=_settings())

    assert client.has_model is False
    with pytest.raises(NoModelConfiguredError) as exc_info:
        _ = client.default_model
    assert "还没有配置任何模型" in exc_info.value.message


def test_complete_with_bare_model_name_falls_back_to_default() -> None:
    """裸模型名（不含 `/`）没有 provider 语义，挑不到就退回默认部署。

    这是 `_ordered()` 里「偏好不是硬约束」保留的部分：OpenAI 风格的裸名
    （`gpt-4o-mini`）永远匹配不上 `provider/model` 形式的 deployment 名，
    这时退回默认部署才是兼容行为。**带 `/` 的不适用这条**，见下面那条用例。
    """
    provider = _StubProvider("p")
    client = LLMClient([Deployment(provider, MODEL)], settings=_settings())

    client.complete("hi", model="gpt-4o-mini")

    assert provider.last_request is not None
    # provider 收到的是 deployment 上的模型，不是请求里那个
    assert provider.last_request.model == MODEL


def test_complete_rejects_unknown_provider_prefix() -> None:
    """带 `/` 的模型名点了不存在的 provider —— 必须报错，不能静默换厂商。

    真实场景：前端 localStorage 里存着已被删除的 `acme/gpt-4o-mini`。
    如果这里退回默认部署，用户以为在跟自己的网关对话，实际拿到的是默认厂商
    的回复，成本也记在默认 key 上 —— 没有任何报错或日志能看出发生过什么。
    """
    provider = _StubProvider("p")
    client = LLMClient([Deployment(provider, MODEL)], settings=_settings())

    with pytest.raises(UnknownModelError) as excinfo:
        client.complete("hi", model="acme/gpt-4o-mini")

    assert "acme/gpt-4o-mini" in str(excinfo.value)
    assert MODEL in (excinfo.value.detail or "")
    # 一个字节都没发给 provider —— 这是「不静默转发」的直接证据
    assert provider.calls == 0
    assert provider.last_request is None


def test_stream_rejects_unknown_provider_prefix() -> None:
    """流式同样要拦；漏了的话只有流式路径会静默换厂商，最难发现。"""
    provider = _StreamStub("p")
    client = LLMClient([Deployment(provider, MODEL)], settings=_settings())

    with pytest.raises(UnknownModelError):
        list(client.stream("hi", model="gone/gpt-4o-mini"))

    assert provider.calls == 0


def test_complete_accepts_known_provider_prefix() -> None:
    """反向用例：真存在的具名 provider 不该被这条校验误伤。"""
    default_p = _StubProvider("p", content="默认的")
    named_p = _StubProvider("q", content="点名的")
    client = LLMClient(
        [Deployment(default_p, MODEL), Deployment(named_p, "acme/gpt-4o-mini")],
        settings=_settings(),
        policy=RetryPolicy(max_attempts=1, jitter=False),
        cooldown=CooldownRegistry(fail_threshold=10),
    )

    response = client.complete("hi", model="acme/gpt-4o-mini")

    assert response.content == "点名的"
    assert named_p.calls == 1
    assert default_p.calls == 0


def test_complete_without_model_uses_default() -> None:
    provider = _StubProvider("p")
    client = LLMClient([Deployment(provider, MODEL)], settings=_settings())

    client.complete("hi")

    assert provider.last_request is not None
    assert provider.last_request.model == MODEL


def test_complete_prefers_requested_model_in_chain() -> None:
    """点名另一个 deployment 时，它应该先被尝试（而不是永远用第一个）。"""
    default_p = _StubProvider("default", content="默认")
    target_p = _StubProvider("target", content="点名")
    client = LLMClient(
        [Deployment(default_p, MODEL), Deployment(target_p, "acme/gpt-4o-mini")],
        settings=_settings(),
        policy=RetryPolicy(max_attempts=1, jitter=False),
        cooldown=CooldownRegistry(fail_threshold=10),
    )

    response = client.complete("hi", model="acme/gpt-4o-mini")

    assert response.content == "点名"
    assert target_p.calls == 1
    assert default_p.calls == 0


def test_stream_prefers_requested_model() -> None:
    """流式路径也要走同一套排序；漏了的话对话页选模型只对流式无效，最难发现。"""
    default_p = _StubProvider("default")
    target_p = _StreamStub("target")
    client = LLMClient(
        [Deployment(default_p, MODEL), Deployment(target_p, "acme/gpt-4o-mini")],
        settings=_settings(),
        policy=RetryPolicy(max_attempts=1, jitter=False),
        cooldown=CooldownRegistry(fail_threshold=10),
    )

    assert list(client.stream("hi", model="acme/gpt-4o-mini")) == ["ok"]

    assert target_p.last_request is not None
    assert target_p.last_request.model == "acme/gpt-4o-mini"
    assert default_p.calls == 0


class _StreamStub(_StubProvider):
    """只补 `complete_stream` 需要的那部分；`BaseProvider` 的模板方法负责其余。"""

    def complete_stream(
        self,
        req: LLMRequest,
        *,
        on_usage: object = None,
    ) -> Iterator[str]:
        self.calls += 1
        self.last_request = req
        yield "ok"


def test_complete_rejects_requests_over_the_context_budget() -> None:
    """超预算的请求在本地就拒，一次上游都不该打。"""
    provider = _StubProvider("stub")
    client = LLMClient([Deployment(provider, "stub/model")], settings=_tiny_budget())

    with pytest.raises(ContextBudgetExceeded):
        client.complete([{"role": "user", "content": "x" * 400}], max_tokens=50)

    assert provider.calls == 0


def test_stream_rejects_requests_over_the_context_budget() -> None:
    provider = _StubProvider("stub")
    client = LLMClient([Deployment(provider, "stub/model")], settings=_tiny_budget())

    with pytest.raises(ContextBudgetExceeded):
        list(client.stream([{"role": "user", "content": "x" * 400}], max_tokens=50))

    assert provider.calls == 0


def test_midstream_failures_open_circuit_without_replaying_output() -> None:
    class BrokenStream(_StreamStub):
        def complete_stream(self, req: LLMRequest, *, on_usage: object = None) -> Iterator[str]:
            yield "partial"
            raise ProviderTimeoutError("upstream stopped")

    primary = Deployment(BrokenStream("primary"), "primary/chat")
    backup = _StreamStub("backup")
    client = LLMClient(
        [primary, Deployment(backup, "backup/chat")],
        settings=_settings(),
        cooldown=CooldownRegistry(fail_threshold=2),
    )

    for _ in range(2):
        stream = client.stream("hello")
        assert next(stream) == "partial"
        with pytest.raises(ProviderTimeoutError):
            next(stream)

    assert backup.calls == 0
    assert client.cooldown.state(primary.key) is CircuitState.OPEN
    assert list(client.stream("hello")) == ["ok"]


def test_neutral_error_releases_half_open_probe() -> None:
    provider = _StubProvider("primary", error=ContextWindowExceeded("too long"))
    deployment = Deployment(provider, "primary/chat")
    breaker = CooldownRegistry(fail_threshold=1, cooldown_s=1)
    breaker.record_failure(deployment.key, now=0)
    client = LLMClient([deployment], settings=_settings(), cooldown=breaker)

    for _ in range(2):
        with pytest.raises(ContextWindowExceeded):
            client.complete("hello")

    assert provider.calls == 2
    assert breaker.state(deployment.key) is CircuitState.HALF_OPEN

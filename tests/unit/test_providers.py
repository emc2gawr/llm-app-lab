"""W1-D5：Provider 抽象层测试。

覆盖：MockProvider 模板方法、BaseProvider 抽象性、异常映射（超时/429/500）。
用假 httpx.Client，绝不联网。
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import ProviderError, ProviderTimeoutError, RateLimitError
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse


def _settings() -> Settings:
    # 显式构造，不依赖 .env 里有没有真实 key
    return Settings.model_validate(
        {
            "LLM_API_KEY": "sk-test",
            "LLM_BASE_URL": "https://example.com",
            "LLM_MODEL": "deepseek-flash",
        }
    )


class _FakeResponse:
    def __init__(self, status_code: int = 200, payload: dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self._payload = payload or {
            "model": "deepseek-flash",
            "choices": [{"message": {"role": "assistant", "content": "你好"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        }

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://example.com/chat/completions")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("bad status", request=request, response=response)

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeClient:
    response: _FakeResponse = _FakeResponse()
    exc: Exception | None = None

    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def post(self, *args: object, **kwargs: object) -> _FakeResponse:
        if self.exc is not None:
            raise self.exc
        return self.response


class _DummyProvider(BaseProvider):
    name = "dummy"

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        return "https://example.com/chat/completions", {}, {"model": req.model}

    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        return LLMResponse(
            content="ok",
            model=req.model,
            provider=self.name,
            usage=Usage(prompt_tokens=2, completion_tokens=1),
        )


@pytest.fixture(autouse=True)
def _patch_client(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeClient.exc = None
    _FakeClient.response = _FakeResponse()
    monkeypatch.setattr("lab.providers.base.httpx.Client", _FakeClient)


def test_base_provider_is_abstract() -> None:
    with pytest.raises(TypeError):
        BaseProvider(settings=_settings())  # type: ignore[abstract]


def test_mock_provider_returns_unified_response() -> None:
    from lab.providers.mock import MockProvider

    provider = MockProvider(settings=_settings())
    resp = provider.complete(
        LLMRequest(messages=[{"role": "user", "content": "hi"}], model="deepseek/deepseek-flash")
    )
    assert resp.content == "mock response"
    assert resp.provider == "mock"
    assert resp.usage == Usage(prompt_tokens=5, completion_tokens=3)
    # 5 * 0.30/1M + 3 * 1.20/1M = 1.5e-6 + 3.6e-6 = 5.1e-6
    assert resp.cost_usd == pytest.approx(5.1e-6)
    assert resp.latency_ms >= 0


def test_complete_maps_timeout() -> None:
    _FakeClient.exc = httpx.TimeoutException("read timed out")
    with pytest.raises(ProviderTimeoutError):
        _DummyProvider(settings=_settings()).complete(
            LLMRequest(
                messages=[{"role": "user", "content": "hi"}], model="deepseek/deepseek-flash"
            )
        )


def test_complete_maps_429_to_rate_limit() -> None:
    _FakeClient.response = _FakeResponse(status_code=429)
    with pytest.raises(RateLimitError):
        _DummyProvider(settings=_settings()).complete(
            LLMRequest(
                messages=[{"role": "user", "content": "hi"}], model="deepseek/deepseek-flash"
            )
        )


def test_complete_maps_500_to_provider_error() -> None:
    _FakeClient.response = _FakeResponse(status_code=500)
    with pytest.raises(ProviderError):
        _DummyProvider(settings=_settings()).complete(
            LLMRequest(
                messages=[{"role": "user", "content": "hi"}], model="deepseek/deepseek-flash"
            )
        )

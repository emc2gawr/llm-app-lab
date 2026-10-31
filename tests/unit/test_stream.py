"""W2-D2：流式能力测试（Provider + LLMClient，全部用假 HTTP，不联网）。

覆盖：
- MockProvider 按字符产出
- OpenAI 兼容 SSE 解析（data: {...} + [DONE]）
- 流式超时映射（连接阶段 + 读取中途）
- LLMClient.stream 委托链
- 流式 fallback：只在第一个 chunk 之前切换 provider
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from lab.core.client import LLMClient
from lab.core.config import Settings
from lab.core.errors import ProviderError, ProviderTimeoutError
from lab.core.router import Deployment, FallbackChain
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse
from lab.providers.mock import MockProvider
from lab.providers.openai_compat import OpenAICompatProvider


def _settings() -> Settings:
    return Settings.model_validate(
        {
            "LLM_API_KEY": "sk-test",
            "LLM_BASE_URL": "https://example.com",
            "LLM_MODEL": "deepseek-flash",
        }
    )


class _FakeStreamResponse:
    """极简版 httpx.Response：只实现流式路径用到的接口。"""

    def __init__(
        self,
        lines: list[str],
        status_code: int = 200,
        iter_exc: Exception | None = None,
    ) -> None:
        self._lines = lines
        self.status_code = status_code
        self._iter_exc = iter_exc

    def __enter__(self) -> _FakeStreamResponse:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://example.com/chat/completions")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("bad status", request=request, response=response)

    def iter_lines(self) -> Iterator[str]:
        if self._iter_exc is not None:
            raise self._iter_exc
        yield from self._lines


class _FakeStreamClient:
    """极简版 httpx.Client：只实现 context manager + stream()。"""

    lines: list[str] = []
    exc: Exception | None = None
    iter_exc: Exception | None = None
    last_json: dict[str, Any] = {}

    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    def __enter__(self) -> _FakeStreamClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def stream(self, method: str, url: str, **kwargs: Any) -> _FakeStreamResponse:
        type(self).last_json = kwargs.get("json", {})
        if self.exc is not None:
            raise self.exc
        return _FakeStreamResponse(self.lines, iter_exc=self.iter_exc)


def _req() -> LLMRequest:
    return LLMRequest(
        messages=[{"role": "user", "content": "hi"}],
        model="deepseek/deepseek-flash",
        stream=True,
    )


def test_mock_provider_stream_yields_chunks() -> None:
    """MockProvider 按字符切块，测试可预测。"""
    provider = MockProvider(settings=_settings(), content="你好")

    assert list(provider.complete_stream(_req())) == ["你", "好"]


def test_openai_compat_stream_parses_sse(monkeypatch: pytest.MonkeyPatch) -> None:
    """SSE 的 data: 行被解析成 delta.content，[DONE] 结束。"""
    _FakeStreamClient.lines = [
        'data: {"choices":[{"delta":{"content":"你"}}]}',
        "",
        'data: {"choices":[{"delta":{"content":"好"}}]}',
        "data: [DONE]",
    ]
    _FakeStreamClient.exc = None
    monkeypatch.setattr("lab.providers.base.httpx.Client", _FakeStreamClient)

    provider = OpenAICompatProvider(
        settings=_settings(), base_url="https://example.com", api_key="sk-test"
    )

    assert list(provider.complete_stream(_req())) == ["你", "好"]
    # 流式请求必须强制 stream=true，不能依赖调用方传对
    assert _FakeStreamClient.last_json["stream"] is True


def test_stream_maps_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """流式请求在连接阶段超时，映射成 ProviderTimeoutError。"""
    _FakeStreamClient.lines = []
    _FakeStreamClient.exc = httpx.TimeoutException("read timed out")
    monkeypatch.setattr("lab.providers.base.httpx.Client", _FakeStreamClient)

    provider = OpenAICompatProvider(
        settings=_settings(), base_url="https://example.com", api_key="sk-test"
    )

    with pytest.raises(ProviderTimeoutError):
        list(provider.complete_stream(_req()))


def test_stream_maps_read_timeout_midway(monkeypatch: pytest.MonkeyPatch) -> None:
    """已经建立连接、读取 SSE 行时超时，也要映射成 ProviderTimeoutError。"""
    _FakeStreamClient.lines = []
    _FakeStreamClient.exc = None
    monkeypatch.setattr(
        _FakeStreamClient, "iter_exc", httpx.ReadTimeout("read timed out")
    )
    monkeypatch.setattr("lab.providers.base.httpx.Client", _FakeStreamClient)

    provider = OpenAICompatProvider(
        settings=_settings(), base_url="https://example.com", api_key="sk-test"
    )

    with pytest.raises(ProviderTimeoutError):
        list(provider.complete_stream(_req()))


def test_client_stream_delegates_to_provider() -> None:
    """LLMClient.stream 会经过 FallbackChain，最终拿到 provider 的文本增量。"""
    provider = MockProvider(settings=_settings(), content="abc")
    client = LLMClient([Deployment(provider, "mock/mock")], settings=_settings())

    assert list(client.stream("hi")) == ["a", "b", "c"]


class _FailingProvider(BaseProvider):
    """第一个 chunk 就失败的主 provider，用来验证流式 fallback。"""

    name = "failing"

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        return "https://example.com/chat/completions", {}, {}

    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        raise NotImplementedError

    def complete_stream(self, req: LLMRequest) -> Iterator[str]:
        raise ProviderError("主 provider 连接失败")
        yield  # pragma: no cover  # 让函数成为生成器


def test_fallback_switches_provider_before_first_chunk() -> None:
    """主 provider 在第一个 chunk 前失败 → 自动切备用；已输出后则不切换。"""
    failing = _FailingProvider(settings=_settings())
    backup = MockProvider(settings=_settings(), content="备用")
    chain = FallbackChain(
        [Deployment(failing, "failing/m1"), Deployment(backup, "mock/m2")]
    )

    assert "".join(chain.complete_stream(_req())) == "备用"

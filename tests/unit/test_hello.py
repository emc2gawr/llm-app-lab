"""W1-D4：chat() 的成败分支测试。用假的 httpx.Client 顶替真实网络，绝不联网。

覆盖：正常返回 / 超时 / 连接失败 / HTTP 5xx 四种情况。
D5 加了重试逻辑后，会再补一条"重试后成功"的用例。
"""

from __future__ import annotations

import httpx
import pytest

from lab import hello
from lab.core.config import get_settings
from lab.core.errors import ProviderError, ProviderTimeoutError


class _FakeResponse:
    """伪造 httpx.Response 的最小接口：raise_for_status() + json()。"""

    def __init__(self, status_code: int = 200, payload: dict | None = None) -> None:
        self.status_code = status_code
        self._payload = payload or {
            "model": "deepseek-flash",
            "choices": [{"message": {"role": "assistant", "content": "你好"}}],
            "usage": {"total_tokens": 12},
        }

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("bad status", request=request, response=response)

    def json(self) -> dict:
        return self._payload


class _FakeClient:
    """替代 httpx.Client 的上下文管理器；post() 按类属性决定返回还是抛错。"""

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


@pytest.fixture(autouse=True)
def _patch_client(monkeypatch: pytest.MonkeyPatch) -> None:
    # 每个用例前重置假 client 的状态，并把 hello 里的 httpx.Client 换成假的
    _FakeClient.exc = None
    _FakeClient.response = _FakeResponse()
    monkeypatch.setattr(hello.httpx, "Client", _FakeClient)
    get_settings.cache_clear()


def test_chat_success_returns_json() -> None:
    data = hello.chat("hi")
    assert data["choices"][0]["message"]["content"] == "你好"


def test_chat_timeout_maps_to_provider_timeout() -> None:
    _FakeClient.exc = httpx.TimeoutException("read timed out")
    with pytest.raises(ProviderTimeoutError):
        hello.chat("hi")


def test_chat_connect_error_maps_to_provider_error() -> None:
    _FakeClient.exc = httpx.ConnectError("connection refused")
    with pytest.raises(ProviderError):
        hello.chat("hi")


def test_chat_http_error_maps_to_provider_error() -> None:
    _FakeClient.response = _FakeResponse(status_code=500)
    with pytest.raises(ProviderError):
        hello.chat("hi")

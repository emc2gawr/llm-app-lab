"""W3-D3：HTTP 语义测试（respx 假传输层，不联网、不花钱）。

为什么要有这一层：`tests/api/test_api_integration.py` 里 `_FakeHTTPClient` 只会
「假装成功」，于是 429、超时、坏 JSON 这些真正会出事的路径**一行都没被测到**。
这里用 respx 在 httpx 的 transport 层拦截：请求真的走 `httpx.Client`，只是出口被
换成内存里的假服务器——所以测的是我们自己的 `BaseProvider.complete/complete_stream`
里的异常映射、重试次数、SSE 解析，而不是 mock 的返回值。

保留了手写 fake provider（`test_retry.py` 等）：那一层测的是 retry/fallback 的**策略**
（不需要真实 HTTP），这一层测的是**协议转换**（必须有真实 HTTP 客户端）。两者不重复。
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

from lab.core.config import Settings
from lab.core.errors import (
    ProviderConnectionError,
    ProviderError,
    ProviderServerError,
    ProviderTimeoutError,
    RateLimitError,
)
from lab.core.retry import RetryPolicy, call_with_retry
from lab.providers.base import LLMRequest
from lab.providers.openai_compat import OpenAICompatProvider

BASE_URL = "https://api.deepseek.com"
URL = f"{BASE_URL}/chat/completions"
MODEL = "deepseek/deepseek-flash"


def _settings(**overrides: Any) -> Settings:
    return Settings.model_validate(
        {
            "LLM_API_KEY": "sk-test",
            "LLM_BASE_URL": BASE_URL,
            "LLM_MODEL": "deepseek-flash",
            **overrides,
        }
    )


def _provider(**overrides: Any) -> OpenAICompatProvider:
    return OpenAICompatProvider(_settings(**overrides))


def _request(**kwargs: Any) -> LLMRequest:
    return LLMRequest(messages=[{"role": "user", "content": "hi"}], model=MODEL, **kwargs)


def _chat_payload(content: str = "你好", **usage: int) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "model": "deepseek-flash",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
        "usage": {
            "prompt_tokens": usage.get("prompt_tokens", 8),
            "completion_tokens": usage.get("completion_tokens", 4),
            "prompt_cache_hit_tokens": usage.get("cached_tokens", 0),
        },
    }


def _sse(*chunks: str) -> str:
    """拼出 SSE 文本：每个 data 行后面跟一个空行（事件分隔符）。"""
    return "".join(f"data: {chunk}\n\n" for chunk in chunks)


def json_body(request: httpx.Request) -> dict[str, Any]:
    """读回真正发出去的请求体：断言「我们发什么」比断言「mock 收到什么」硬。"""
    body: dict[str, Any] = json.loads(request.content)
    return body


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """把退避等待变成记录：既不让测试真的 sleep，又能断言退避序列。"""
    delays: list[float] = []
    monkeypatch.setattr("lab.core.retry.time.sleep", delays.append)
    return delays


def _call(provider: OpenAICompatProvider, *, attempts: int = 3) -> Any:
    """走真实的 retry 包装：返回 (结果, 尝试次数)。"""
    return call_with_retry(
        lambda: provider.complete(_request()),
        RetryPolicy(max_attempts=attempts, jitter=False),
    )


# ---------------------------------------------------------------- 请求侧


@respx.mock
def test_complete_sends_expected_url_headers_and_body() -> None:
    """请求真的被组装成 OpenAI 兼容格式：URL、鉴权头、去掉厂商前缀的 model。"""
    route = respx.post(URL).mock(return_value=httpx.Response(200, json=_chat_payload()))

    response, attempts = _call(_provider())

    assert attempts == 1
    request = route.calls.last.request
    assert str(request.url) == URL
    assert request.headers["Authorization"] == "Bearer sk-test"
    body = json_body(request)
    assert body["model"] == "deepseek-flash"  # 前缀已剥离
    assert body["stream"] is False
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["temperature"] == 0.7
    assert "max_tokens" not in body  # 未指定就不该下发

    assert response.content == "你好"
    assert response.provider == "openai"
    assert response.model == "deepseek-flash"
    assert response.usage.prompt_tokens == 8
    assert response.cost_usd > 0  # 成本由 estimate_cost 算出，不是上游给的
    assert response.latency_ms >= 0


@respx.mock
def test_max_tokens_and_response_format_are_passed_through() -> None:
    """max_tokens / response_format 属于「请求侧约束」，必须原样到达上游。"""
    route = respx.post(URL).mock(return_value=httpx.Response(200, json=_chat_payload()))

    _provider().complete(_request(max_tokens=64, response_format={"type": "json_object"}))

    body = json_body(route.calls.last.request)
    assert body["max_tokens"] == 64
    assert body["response_format"] == {"type": "json_object"}


# ---------------------------------------------------------------- 异常映射 + 重试次数


@respx.mock
def test_read_timeout_maps_to_timeout_error_and_retries_three_times() -> None:
    """ReadTimeout 属于可重试白名单：映射成 ProviderTimeoutError，且跑满 3 次。"""
    route = respx.post(URL).mock(side_effect=httpx.ReadTimeout("read timed out"))

    with pytest.raises(ProviderTimeoutError):
        _call(_provider())

    assert route.call_count == 3


@respx.mock
def test_connect_error_maps_to_connection_error_not_timeout() -> None:
    """连接失败和超时是两类错误：前者连不上（DNS/拒绝），后者连上了但没等到。"""
    respx.post(URL).mock(side_effect=httpx.ConnectError("connection refused"))

    with pytest.raises(ProviderConnectionError):
        _call(_provider())


@respx.mock
def test_rate_limit_429_is_retried_then_raised_as_rate_limit_error() -> None:
    route = respx.post(URL).mock(return_value=httpx.Response(429, json={"error": "slow down"}))

    with pytest.raises(RateLimitError):
        _call(_provider())

    assert route.call_count == 3


@respx.mock
def test_server_error_500_maps_to_provider_server_error_and_retries() -> None:
    route = respx.post(URL).mock(return_value=httpx.Response(500, text="boom"))

    with pytest.raises(ProviderServerError):
        _call(_provider())

    assert route.call_count == 3


@respx.mock
def test_client_error_400_is_not_retried() -> None:
    """400 是「请求本身有问题」，重试只是白烧钱：必须一次就抛。"""
    route = respx.post(URL).mock(return_value=httpx.Response(400, json={"error": "bad request"}))

    with pytest.raises(ProviderError) as excinfo:
        _call(_provider())

    assert route.call_count == 1
    assert not isinstance(excinfo.value, (RateLimitError, ProviderServerError))


@respx.mock
def test_retry_recovers_when_second_attempt_succeeds(_no_sleep: list[float]) -> None:
    """第一次超时、第二次成功：结果是成功，且只退避了一次 0.5s。"""
    respx.post(URL).mock(
        side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200, json=_chat_payload("恢复"))]
    )

    response, attempts = _call(_provider())

    assert attempts == 2
    assert response.content == "恢复"
    assert _no_sleep == [pytest.approx(0.5)]


# ---------------------------------------------------------------- SSE 流式


@respx.mock
def test_stream_parses_deltas_until_done_and_sends_stream_flag() -> None:
    route = respx.post(URL).mock(
        return_value=httpx.Response(
            200,
            text=_sse(
                '{"choices":[{"delta":{"content":"你"}}]}',
                '{"choices":[{"delta":{"content":"好"}}]}',
                "[DONE]",
            ),
            headers={"content-type": "text/event-stream"},
        )
    )

    chunks = list(_provider().complete_stream(_request()))

    assert chunks == ["你", "好"]
    assert json_body(route.calls.last.request)["stream"] is True


@respx.mock
def test_stream_ignores_comment_and_unknown_lines() -> None:
    """SSE 里 event:/id:/注释行都不是 data，必须跳过；无 choices 的块也不产出文本。"""
    respx.post(URL).mock(
        return_value=httpx.Response(
            200,
            text=(
                ": keepalive\n\n"
                "event: message\n\n"
                'data: {"choices":[{"delta":{"content":"A"}}]}\n\n'
                'data: {"usage":{"total_tokens":1}}\n\n'
                "data: [DONE]\n\n"
            ),
            headers={"content-type": "text/event-stream"},
        )
    )

    assert list(_provider().complete_stream(_request())) == ["A"]


@respx.mock
def test_stream_broken_json_raises_provider_error() -> None:
    """上游吐了半截 JSON：不能静默丢块，要明确报错（并保留前 200 字符便于排查）。"""
    respx.post(URL).mock(
        return_value=httpx.Response(
            200,
            text=_sse('{"choices":[{"delta":{"content":"A"}}]}', '{"choices":'),
            headers={"content-type": "text/event-stream"},
        )
    )

    generator = _provider().complete_stream(_request())
    assert next(generator) == "A"  # 先正常产出前一块
    with pytest.raises(ProviderError) as excinfo:
        next(generator)
    assert '"choices":' in str(excinfo.value.detail)


@respx.mock
def test_stream_status_error_raised_on_first_next() -> None:
    """流式的状态码错误发生在第一次 next()：生成器函数体此时才执行。"""
    respx.post(URL).mock(return_value=httpx.Response(429, text="slow down"))

    generator = _provider().complete_stream(_request())
    with pytest.raises(RateLimitError):
        next(generator)


@respx.mock
def test_stream_timeout_maps_to_timeout_error() -> None:
    respx.post(URL).mock(side_effect=httpx.ReadTimeout("read timed out"))

    with pytest.raises(ProviderTimeoutError):
        next(_provider().complete_stream(_request()))


@respx.mock
def test_stream_server_error_maps_to_server_error() -> None:
    """流式的 5xx 映射必须和 complete() 一致，否则上层 fallback 判断会分叉。"""
    respx.post(URL).mock(return_value=httpx.Response(500, text="boom"))

    with pytest.raises(ProviderServerError):
        next(_provider().complete_stream(_request()))


@respx.mock
def test_stream_client_error_maps_to_plain_provider_error() -> None:
    """流式的 4xx（非 429）不重试、不升级成 server error，就是普通 ProviderError。"""
    respx.post(URL).mock(return_value=httpx.Response(400, text="bad request"))

    with pytest.raises(ProviderError) as excinfo:
        next(_provider().complete_stream(_request()))

    assert not isinstance(
        excinfo.value, (RateLimitError, ProviderServerError, ProviderTimeoutError)
    )


@respx.mock
def test_stream_connection_error_maps_to_connection_error() -> None:
    respx.post(URL).mock(side_effect=httpx.ConnectError("connection refused"))

    with pytest.raises(ProviderConnectionError):
        next(_provider().complete_stream(_request()))

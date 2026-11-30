"""W1-D5：OpenAI 兼容 provider + registry 测试（不联网）。"""

from __future__ import annotations

import pytest

from lab.core.config import Settings
from lab.core.errors import ConfigError, ProviderServerError
from lab.providers.base import LLMRequest, ToolCall
from lab.providers.mock import MockProvider
from lab.providers.openai_compat import OpenAICompatProvider
from lab.providers.registry import get_provider, parse_model


def _settings() -> Settings:
    return Settings.model_validate({})


def _provider() -> OpenAICompatProvider:
    """显式给地址和密钥：W12 之后构造器不再回落到 `.env`。"""
    return OpenAICompatProvider(base_url="https://api.deepseek.com", api_key="sk-test")


def _request(model: str = "deepseek/deepseek-flash", *, thinking: bool | None = None) -> LLMRequest:
    return LLMRequest(messages=[{"role": "user", "content": "hi"}], model=model, thinking=thinking)


def test_parse_model_with_prefix() -> None:
    assert parse_model("mock/m1") == ("mock", "m1")


def test_parse_model_without_prefix_raises() -> None:
    """W12：没有 `provider/` 前缀直接报错，不再默认成 openai。

    默认成谁都是猜，而猜错的表现是「请求发到了一台用户没指定的服务器」。
    """
    with pytest.raises(ConfigError) as exc_info:
        parse_model("gpt-4o-mini")

    assert "缺少 provider 前缀" in exc_info.value.message


def test_parse_model_unknown_provider_raises() -> None:
    with pytest.raises(ConfigError) as exc_info:
        parse_model("unknown/model")
    assert "未知 provider" in exc_info.value.message


def test_openai_compat_build_request() -> None:
    provider = _provider()
    url, headers, body = provider.build_request(_request())
    assert url == "https://api.deepseek.com/chat/completions"
    assert headers["Authorization"] == "Bearer sk-test"
    assert body["model"] == "deepseek-flash"  # 前缀必须去掉
    assert body["messages"] == [{"role": "user", "content": "hi"}]


def test_openai_compat_build_request_includes_response_format() -> None:
    """JSON mode 参数必须透传到厂商请求体，而不是停在 API 层。"""
    provider = _provider()
    req = LLMRequest(
        messages=[{"role": "user", "content": "hi"}],
        model="deepseek/deepseek-flash",
        response_format={"type": "json_object"},
    )

    _, _, body = provider.build_request(req)

    assert body["response_format"] == {"type": "json_object"}


def test_parse_response_maps_usage_and_cache() -> None:
    provider = _provider()
    payload = {
        "model": "deepseek-flash",
        "choices": [{"message": {"role": "assistant", "content": "你好"}}],
        "usage": {
            "prompt_tokens": 1000,
            "completion_tokens": 500,
            "prompt_cache_hit_tokens": 600,
        },
    }
    resp = provider.parse_response(payload, _request())
    assert resp.content == "你好"
    assert resp.model == "deepseek-flash"
    assert resp.provider == "openai"
    assert resp.usage.prompt_tokens == 1000
    assert resp.usage.completion_tokens == 500
    assert resp.usage.cached_tokens == 600


def test_get_provider_returns_mock() -> None:
    provider = get_provider("mock/m1", settings=_settings())
    assert isinstance(provider, MockProvider)
    assert provider.name == "mock"


def test_openai_compat_build_request_includes_tools() -> None:
    """工具清单必须进请求体：body 是逐键白名单，漏一行就是静默丢掉 tools。"""
    provider = _provider()
    tools = [{"type": "function", "function": {"name": "calculate", "parameters": {}}}]
    req = LLMRequest(
        messages=[{"role": "user", "content": "hi"}],
        model="deepseek/deepseek-flash",
        tools=tools,
    )

    _, _, body = provider.build_request(req)

    assert body["tools"] == tools


def test_parse_response_maps_tool_calls_and_finish_reason() -> None:
    """工具调用必须解析出来，且不能靠 content 判空（实测两者会同时非空）。"""
    provider = _provider()
    payload = {
        "model": "deepseek-flash",
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "我查一下天气",
                    "tool_calls": [
                        {
                            "id": "call_00_abc",
                            "type": "function",
                            "function": {"name": "get_weather", "arguments": '{"city": "北京"}'},
                        },
                        {
                            "id": "call_00_def",
                            "type": "function",
                            # 上游直接给对象而不是 JSON 字符串时也要统一成字符串
                            "function": {"name": "get_weather", "arguments": {"city": "上海"}},
                        },
                        # 下面三条是脏数据：只跳过它们，不能让整个响应变成 500
                        None,
                        {"id": "call_00_ghi"},
                        {"id": "call_00_jkl", "function": {"arguments": "{}"}},
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }

    resp = provider.parse_response(payload, _request())

    assert resp.content == "我查一下天气"
    assert resp.finish_reason == "tool_calls"
    assert resp.tool_calls is not None
    # 脏数据被跳过，只剩两条合法调用
    assert [c.name for c in resp.tool_calls] == ["get_weather", "get_weather"]
    assert [c.id for c in resp.tool_calls] == ["call_00_abc", "call_00_def"]
    assert resp.tool_calls[0].arguments == '{"city": "北京"}'
    assert resp.tool_calls[1].arguments == '{"city": "上海"}'


def test_parse_response_rejects_malformed_payload() -> None:
    """畸形响应要抛可降级的 ProviderServerError，不能是裸 KeyError（500 且不降级）。"""
    provider = _provider()

    with pytest.raises(ProviderServerError):
        provider.parse_response({"choices": []}, _request())
    with pytest.raises(ProviderServerError):
        provider.parse_response({"choices": [{"message": None}]}, _request())


def test_mock_provider_scripted_tool_rounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """脚本模式必须全程离线：脚本耗尽后回文本，不能掉回 super() 真发 HTTP。"""

    def _boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("脚本模式下不该发 HTTP 请求")

    monkeypatch.setattr("lab.providers.base.httpx.Client", _boom)
    provider = MockProvider(
        settings=_settings(),
        content="最终答案",
        tool_call_rounds=[[ToolCall(id="call_1", name="calculate", arguments="{}")]],
    )
    req = _request()

    first = provider.complete(req)
    second = provider.complete(req)

    assert first.tool_calls is not None
    assert [c.name for c in first.tool_calls] == ["calculate"]
    assert first.finish_reason == "tool_calls"
    assert second.tool_calls is None
    assert second.content == "最终答案"
    assert second.finish_reason == "stop"


def test_request_body_carries_thinking_disabled() -> None:
    """关思考要变成上游认识的 `{"type": "disabled"}`；不表态时一个字都不加。"""
    provider = _provider()

    _, _, body = provider.build_request(_request(thinking=False))
    assert body["thinking"] == {"type": "disabled"}

    _, _, body = provider.build_request(_request())
    assert "thinking" not in body

    # True 不额外发字段：推理模型默认就在思考，非推理模型可能不认 enabled。
    _, _, body = provider.build_request(_request(thinking=True))
    assert "thinking" not in body


def test_rejected_thinking_field_is_dropped_for_one_retry() -> None:
    """上游 400/422 不认这个字段时摘掉它；其它状态码原样交给上层映射。"""
    provider = _provider()
    body = {"model": "deepseek-flash", "thinking": {"type": "disabled"}}

    assert provider._retry_body_without_thinking(422, body) == {"model": "deepseek-flash"}
    assert provider._retry_body_without_thinking(400, body) == {"model": "deepseek-flash"}
    # 500 是上游自己的问题，跟字段无关，不能靠摘字段糊过去。
    assert provider._retry_body_without_thinking(500, body) is None
    # 没带这个字段就没什么可摘的。
    assert provider._retry_body_without_thinking(422, {"model": "x"}) is None

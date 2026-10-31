"""W1-D5：OpenAI 兼容 provider + registry 测试（不联网）。"""

from __future__ import annotations

import pytest

from lab.core.config import Settings
from lab.core.errors import ConfigError
from lab.providers.base import LLMRequest
from lab.providers.deepseek import DeepSeekProvider
from lab.providers.openai_compat import OpenAICompatProvider
from lab.providers.registry import get_provider, parse_model


def _settings() -> Settings:
    return Settings.model_validate(
        {
            "LLM_API_KEY": "sk-test",
            "LLM_BASE_URL": "https://api.deepseek.com",
            "LLM_MODEL": "deepseek-flash",
        }
    )


def _request(model: str = "deepseek/deepseek-flash") -> LLMRequest:
    return LLMRequest(messages=[{"role": "user", "content": "hi"}], model=model)


def test_parse_model_with_prefix() -> None:
    assert parse_model("deepseek/deepseek-flash") == ("deepseek", "deepseek-flash")


def test_parse_model_without_prefix_defaults_to_openai() -> None:
    assert parse_model("gpt-4o-mini") == ("openai", "gpt-4o-mini")


def test_parse_model_unknown_provider_raises() -> None:
    with pytest.raises(ConfigError) as exc_info:
        parse_model("unknown/model")
    assert "未知 provider" in exc_info.value.message


def test_openai_compat_build_request() -> None:
    provider = OpenAICompatProvider(settings=_settings())
    url, headers, body = provider.build_request(_request())
    assert url == "https://api.deepseek.com/chat/completions"
    assert headers["Authorization"] == "Bearer sk-test"
    assert body["model"] == "deepseek-flash"  # 前缀必须去掉
    assert body["messages"] == [{"role": "user", "content": "hi"}]


def test_openai_compat_build_request_includes_response_format() -> None:
    """JSON mode 参数必须透传到厂商请求体，而不是停在 API 层。"""
    provider = OpenAICompatProvider(settings=_settings())
    req = LLMRequest(
        messages=[{"role": "user", "content": "hi"}],
        model="deepseek/deepseek-flash",
        response_format={"type": "json_object"},
    )

    _, _, body = provider.build_request(req)

    assert body["response_format"] == {"type": "json_object"}


def test_deepseek_disables_thinking() -> None:
    provider = DeepSeekProvider(settings=_settings())
    _, _, body = provider.build_request(_request())
    assert body["thinking"] == {"type": "disabled"}


def test_parse_response_maps_usage_and_cache() -> None:
    provider = DeepSeekProvider(settings=_settings())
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
    assert resp.provider == "deepseek"
    assert resp.usage.prompt_tokens == 1000
    assert resp.usage.completion_tokens == 500
    assert resp.usage.cached_tokens == 600


def test_get_provider_returns_deepseek() -> None:
    provider = get_provider("deepseek/deepseek-flash", settings=_settings())
    assert isinstance(provider, DeepSeekProvider)
    assert provider.name == "deepseek"

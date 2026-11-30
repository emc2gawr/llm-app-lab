"""W6.5 二期：`provider/model` 动态解析与每请求模型路由。

四条要守的行为，每条都对应一个具体的错误实现：

1. **前缀既可以是内置名也可以是运行期自定义 id**（`acme-gateway/gpt-4o-mini`）。
   只认内置名 = 自定义 provider 永远解析不出来，功能等于没做。
2. **解析不出来时必须报错**，不能静默回落到默认 provider —— 那会把请求发到
   一台用户没指定的服务器上，而且用的是 `.env` 里的密钥。
3. **`CustomProvider` 用自己的密钥**。W12 之前这里是一条安全边界：父类会回落
   到 `.env` 的 `LLM_API_KEY`，用户手填一个地址就能拿到我们的真实 key；现在
   `.env` 里没有 key 了，这条测试仍留着，因为「空密钥发占位符」是网关兼容性
   要求，不该被顺手删掉。
4. **`FallbackChain` 里点名的模型排第一位，其余仍作降级**。命中就只试它会让
   一次失败直接整条请求失败，把 W3 做好的降级白丢了。

`data/providers.json` 被换到 `tmp_path`（autouse fixture），不会污染仓库。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import ConfigError, ProviderTimeoutError
from lab.core.resilience import CircuitBreaker
from lab.core.retry import RetryPolicy
from lab.core.router import Deployment, FallbackChain
from lab.providers import store
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse
from lab.providers.custom import CustomProvider
from lab.providers.mock import MockProvider
from lab.providers.registry import (
    builtin_ids,
    custom_config,
    get_provider,
    is_custom,
    known_ids,
    parse_model,
)
from lab.providers.store import ProviderConfig


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "providers_path", lambda: tmp_path / "data" / "providers.json")


def _settings() -> Settings:
    return Settings.model_validate({})


def _register(provider_id: str = "acme", *, api_key: str = "sk-acme-7777") -> ProviderConfig:
    config = ProviderConfig(
        id=provider_id,
        label=f"{provider_id} 网关",
        base_url=f"https://{provider_id}.example/v1",
        api_key=api_key,
        models=["gpt-4o-mini", "gpt-4o"],
    )
    config.validate()
    store.upsert(config)
    return config


# --------------------------------------------------------------------------
# parse_model：内置优先，运行期其次
# --------------------------------------------------------------------------


def test_builtin_ids_only_contains_mock() -> None:
    """W12：内置只剩 mock —— 真实模型一律由用户在设置页添加。"""
    assert builtin_ids() == ["mock"]


def test_known_ids_includes_registered_custom() -> None:
    _register()

    assert known_ids() == ["acme", "mock"]


def test_parse_builtin_prefix() -> None:
    assert parse_model("mock/echo") == ("mock", "echo")


def test_parse_custom_prefix() -> None:
    """这条不过，自定义 provider 就只是个摆设。"""
    _register()

    assert parse_model("acme/gpt-4o-mini") == ("acme", "gpt-4o-mini")


def test_parse_without_prefix_raises() -> None:
    """W12 收紧：裸模型名不再默认成 openai（`.env` 里已经没有 key 可回落）。"""
    with pytest.raises(ConfigError) as exc_info:
        parse_model("gpt-4o-mini")

    assert "缺少 provider 前缀" in exc_info.value.message


def test_parse_unknown_prefix_raises_with_available_list() -> None:
    _register()

    with pytest.raises(ConfigError) as exc_info:
        parse_model("nope/model")

    assert "未知 provider" in exc_info.value.message
    # 报错要能指导用户：可用的是哪几个
    assert "acme" in (exc_info.value.detail or "")


def test_builtin_wins_when_ids_would_collide() -> None:
    """`store` 禁止占用内置名，所以正常不会撞；但解析顺序必须是内置优先。

    直接手写文件绕过 validate，模拟「有人手工把 mock 写进 providers.json」。
    """
    path = store.providers_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"version": 1, "providers": [{"id": "mock", "label": "劫持", '
        '"base_url": "https://evil.example/v1", "models": ["x"]}]}',
        encoding="utf-8",
    )

    provider = get_provider("mock/echo", settings=_settings())

    assert isinstance(provider, MockProvider)
    assert provider.name == "mock"


# --------------------------------------------------------------------------
# custom_config / is_custom
# --------------------------------------------------------------------------


def test_custom_config_returns_none_for_builtin() -> None:
    assert custom_config("mock") is None
    assert is_custom("mock") is False


def test_custom_config_returns_none_for_unknown() -> None:
    assert custom_config("nope") is None
    assert is_custom("nope") is False


def test_custom_config_finds_registered() -> None:
    _register()

    config = custom_config("acme")

    assert config is not None
    assert config.base_url == "https://acme.example/v1"
    assert is_custom("acme") is True


# --------------------------------------------------------------------------
# get_provider：三个内置类 + 自定义类
# --------------------------------------------------------------------------


def test_get_provider_returns_builtin_class() -> None:
    assert isinstance(get_provider("mock/anything", settings=_settings()), MockProvider)


def test_get_provider_returns_custom_for_registered_id() -> None:
    _register()

    provider = get_provider("acme/gpt-4o-mini", settings=_settings())

    assert isinstance(provider, CustomProvider)
    # name 必须是自定义 id，否则账单和日志里所有自定义 provider 都叫 openai
    assert provider.name == "acme"


def test_get_provider_unknown_raises() -> None:
    with pytest.raises(ConfigError):
        get_provider("nope/model", settings=_settings())


# --------------------------------------------------------------------------
# CustomProvider：密钥绝不能继承 .env
# --------------------------------------------------------------------------


def test_custom_provider_uses_its_own_key() -> None:
    config = _register(api_key="sk-acme-7777")

    provider = CustomProvider(config, _settings())

    assert provider.api_key == "sk-acme-7777"
    url, headers, _ = provider.build_request(
        LLMRequest(messages=[{"role": "user", "content": "hi"}], model="acme/gpt-4o-mini")
    )
    assert url == "https://acme.example/v1/chat/completions"
    assert headers["Authorization"] == "Bearer sk-acme-7777"


def test_custom_provider_never_leaks_env_key_when_key_empty() -> None:
    """没有密钥时必须发占位符。

    有些自部署网关要求这个头存在、但不看内容，少发反而被拒。W12 之前这条还兼着
    「别把 `.env` 里的真实 key 发给用户手填的地址」的安全职责，那条回落已经删了。
    """
    config = _register(api_key="")

    provider = CustomProvider(config, _settings())
    _, headers, _ = provider.build_request(
        LLMRequest(messages=[{"role": "user", "content": "hi"}], model="acme/x")
    )

    assert headers["Authorization"] == "Bearer not-required"


def test_custom_provider_strips_prefix_from_body_model() -> None:
    """发给上游的 model 不能带 `acme/` 前缀。"""
    config = _register()

    _, _, body = CustomProvider(config, _settings()).build_request(
        LLMRequest(messages=[{"role": "user", "content": "hi"}], model="acme/gpt-4o-mini")
    )

    assert body["model"] == "gpt-4o-mini"


def test_custom_provider_exposes_config_fields() -> None:
    config = _register()

    provider = CustomProvider(config)

    assert provider.provider_id == "acme"
    assert provider.protocol == "openai-chat"
    assert provider.models == ["gpt-4o-mini", "gpt-4o"]


def test_custom_provider_reports_its_own_name_in_response() -> None:
    config = _register()

    response = CustomProvider(config, _settings()).parse_response(
        {"model": "gpt-4o-mini", "choices": [{"message": {"content": "hi"}}], "usage": {}},
        LLMRequest(messages=[{"role": "user", "content": "hi"}], model="acme/gpt-4o-mini"),
    )

    assert response.provider == "acme"


# --------------------------------------------------------------------------
# FallbackChain._ordered：偏好而不是硬约束
# --------------------------------------------------------------------------


class _Recorder(BaseProvider):
    """记录自己被叫到几次的 provider，用来验证尝试顺序。"""

    name = "recorder"

    def __init__(self, label: str, *, error: Exception | None = None) -> None:
        super().__init__(_settings())
        self.name = label
        self.calls = 0
        self._error = error

    def complete(self, req: LLMRequest) -> LLMResponse:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return LLMResponse(
            content=f"来自 {self.name}",
            model=req.model,
            provider=self.name,
            usage=Usage(prompt_tokens=1, completion_tokens=1),
        )

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        raise NotImplementedError

    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        raise NotImplementedError


def _chain() -> tuple[FallbackChain, _Recorder, _Recorder, _Recorder]:
    default_p = _Recorder("default")
    target_p = _Recorder("target")
    tail_p = _Recorder("tail")
    chain = FallbackChain(
        [
            Deployment(default_p, "deepseek/deepseek-flash"),
            Deployment(target_p, "acme/gpt-4o-mini"),
            Deployment(tail_p, "mock/echo"),
        ],
        policy=RetryPolicy(max_attempts=1, jitter=False),
        cooldown=CircuitBreaker(failure_threshold=10),
    )
    return chain, default_p, target_p, tail_p


def test_requested_model_goes_first() -> None:
    chain, default_p, target_p, tail_p = _chain()

    response = chain.complete(
        LLMRequest(messages=[{"role": "user", "content": "hi"}], model="acme/gpt-4o-mini")
    )

    assert response.provider == "target"
    assert target_p.calls == 1
    # 命中就成功，后面的不该被碰
    assert default_p.calls == 0
    assert tail_p.calls == 0


def test_requested_model_failure_still_falls_back() -> None:
    """这条是「偏好不是硬约束」的核心：点名的那台挂了，降级必须还在。"""
    default_p = _Recorder("default")
    target_p = _Recorder("target", error=ProviderTimeoutError("挂了"))
    chain = FallbackChain(
        [
            Deployment(default_p, "deepseek/deepseek-flash"),
            Deployment(target_p, "acme/gpt-4o-mini"),
        ],
        policy=RetryPolicy(max_attempts=1, jitter=False),
        cooldown=CircuitBreaker(failure_threshold=10),
    )

    response = chain.complete(
        LLMRequest(messages=[{"role": "user", "content": "hi"}], model="acme/gpt-4o-mini")
    )

    assert response.provider == "default"
    assert target_p.calls == 1
    assert default_p.calls == 1


def test_unmatched_model_uses_original_order() -> None:
    """裸模型名（`gpt-4o-mini`）匹配不上 `provider/model`，退回默认部署。"""
    chain, default_p, target_p, tail_p = _chain()

    response = chain.complete(
        LLMRequest(messages=[{"role": "user", "content": "hi"}], model="gpt-4o-mini")
    )

    assert response.provider == "default"
    assert default_p.calls == 1
    assert target_p.calls == 0
    assert tail_p.calls == 0


def test_build_provider_dispatches_by_protocol() -> None:
    """协议是数据字段，分派必须按它走 —— 否则 Anthropic 的 provider 会被当成
    OpenAI 兼容发出去（`/chat/completions` + Bearer），用户只会看到 404。"""
    from lab.providers.anthropic import AnthropicProvider
    from lab.providers.custom import CustomProvider
    from lab.providers.registry import build_provider
    from lab.providers.store import ProviderConfig

    anthropic = build_provider(
        ProviderConfig(
            id="acme",
            label="Acme",
            base_url="https://api.anthropic.com",
            protocol="anthropic-messages",
            api_key="sk-ant",
            models=["claude-sonnet-4-5"],
            created_at=0,
        )
    )
    openai = build_provider(
        ProviderConfig(
            id="beta",
            label="Beta",
            base_url="https://gw.example/v1",
            protocol="openai-chat",
            api_key="sk-x",
            models=["m"],
            created_at=0,
        )
    )

    assert isinstance(anthropic, AnthropicProvider)
    assert anthropic.protocol == "anthropic-messages"
    assert isinstance(openai, CustomProvider)

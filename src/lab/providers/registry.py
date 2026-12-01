"""模型路由：解析 `provider/model` 前缀，按 provider 名拿实例。
前缀同时是价格表的键（`pricing.json` 里必须是全名）。
真实模型全部来自运行期 provider，内置只剩 `mock`；查找内置优先、运行期其次。"""

from __future__ import annotations

from lab.core.config import Settings
from lab.core.errors import ConfigError
from lab.providers.anthropic import AnthropicProvider
from lab.providers.base import BaseProvider
from lab.providers.custom import CustomProvider
from lab.providers.mock import MockProvider
from lab.providers.store import PROTOCOL_ANTHROPIC, ProviderConfig
from lab.providers.store import get_one as _get_one
from lab.providers.store import load_all as _load_all

#: 内置 provider 只剩 `mock`：真实模型由用户在设置页添加，mock 供评测与单测使用。
#: 内置名在 `store.RESERVED_IDS` 里禁止占用，所以两边不会撞上。
_REGISTRY: dict[str, type[BaseProvider]] = {
    "mock": MockProvider,
}


def builtin_ids() -> list[str]:
    """内置 provider 名（给 UI 展示「哪些名字不能用」）。"""
    return sorted(_REGISTRY)


def known_ids() -> list[str]:
    """内置 + 运行期自定义，去重排序。"""
    return sorted(set(_REGISTRY) | {config.id for config in _load_all()})


def custom_config(provider: str) -> ProviderConfig | None:
    """拿运行期自定义 provider 的配置；不存在返回 None。"""
    # 每次读一次 `data/providers.json`，故意不加缓存：漏掉失效会让删掉的 provider 继续被请求。
    return _get_one(provider)


def is_custom(provider: str) -> bool:
    return provider not in _REGISTRY and custom_config(provider) is not None


def parse_model(model: str) -> tuple[str, str]:
    """'acme/gpt-4o-mini' -> ('acme', 'gpt-4o-mini')；没有前缀、前缀未知都抛 `ConfigError`。"""
    if "/" not in model:
        available = ", ".join(known_ids()) or "(无)"
        raise ConfigError(
            f"模型名缺少 provider 前缀: {model}",
            detail=f"写成 provider/model（例如 acme/gpt-4o-mini）；已配置: {available}",
        )
    provider, name = model.split("/", 1)
    if provider in _REGISTRY or custom_config(provider) is not None:
        return provider, name
    raise ConfigError(
        f"未知 provider: {provider}",
        detail=f"可用: {', '.join(known_ids())}",
    )


def build_provider(config: ProviderConfig, settings: Settings | None = None) -> BaseProvider:
    """按 `config.protocol` 选协议实现：唯一一处「协议名 → 类」的映射，新增协议只改这里。"""
    if config.protocol == PROTOCOL_ANTHROPIC:
        return AnthropicProvider(config, settings)
    # 未知协议走 OpenAI 兼容：`validate()` 已拦过非法值，只剩「新增协议、旧代码没更新」，兜底比 500 好。
    return CustomProvider(config, settings)


def get_provider(model: str, settings: Settings | None = None) -> BaseProvider:
    """按模型字符串拿到对应的 provider 实例。"""
    provider_name, _ = parse_model(model)
    builtin = _REGISTRY.get(provider_name)
    if builtin is not None:
        return builtin(settings=settings)
    config = custom_config(provider_name)
    if config is None:  # pragma: no cover - parse_model 已经拦过一次
        raise ConfigError(f"未知 provider: {provider_name}")
    return build_provider(config, settings)


__all__ = [
    "build_provider",
    "builtin_ids",
    "custom_config",
    "get_provider",
    "is_custom",
    "known_ids",
    "parse_model",
]

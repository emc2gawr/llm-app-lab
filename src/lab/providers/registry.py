"""模型路由：解析 `provider/model` 前缀，按 provider 名拿实例。

对应 LiteLLM 的 `get_llm_provider()`：
- 前缀决定用哪个 provider 类
- 前缀同时是价格表的键（`pricing.json` 里也必须是全名）

设置页二期加了一层「运行期 provider」：用户可以在 Web UI 里新建一个 OpenAI 兼容
provider，它的 id 就变成新的合法前缀（`acme-gateway/gpt-4o-mini`）。查找顺序是
**内置优先、运行期其次**——内置名在 `store.RESERVED_IDS` 里被禁止占用，两边不会
真的撞上，但先查内置能让「内置 provider 永远可用」不依赖运行期文件的状态。
"""

from __future__ import annotations

from lab.core.config import Settings
from lab.core.errors import ConfigError
from lab.providers.base import BaseProvider
from lab.providers.custom import CustomProvider
from lab.providers.deepseek import DeepSeekProvider
from lab.providers.mock import MockProvider
from lab.providers.openai_compat import OpenAICompatProvider
from lab.providers.store import ProviderConfig
from lab.providers.store import get_one as _get_one
from lab.providers.store import load_all as _load_all

_REGISTRY: dict[str, type[BaseProvider]] = {
    "deepseek": DeepSeekProvider,
    "openai": OpenAICompatProvider,
    "mock": MockProvider,
}


def builtin_ids() -> list[str]:
    """内置 provider 名（给 UI 展示「哪些名字不能用」）。"""
    return sorted(_REGISTRY)


def known_ids() -> list[str]:
    """内置 + 运行期自定义，去重排序。"""
    return sorted(set(_REGISTRY) | {config.id for config in _load_all()})


def custom_config(provider: str) -> ProviderConfig | None:
    """拿运行期自定义 provider 的配置；不存在返回 None。

    每次调用都读一次 `data/providers.json`（几 KB）：这里**故意不加缓存**。
    加缓存就要处理失效，而唯一的写入方是同一进程里的 `/admin/providers`，
    忘记失效的表现是「界面里删了 provider，请求还在往那台服务器发」——
    用一个 KB 级读文件换掉一整类竞态，划算。
    """
    return _get_one(provider)


def is_custom(provider: str) -> bool:
    return provider not in _REGISTRY and custom_config(provider) is not None


def parse_model(model: str) -> tuple[str, str]:
    """'deepseek/deepseek-flash' -> ('deepseek', 'deepseek-flash')。

    没有前缀时默认 `openai`（历史行为，`tests/unit/test_provider_impl.py:34` 断言）；
    前缀既不是内置也不是运行期自定义时抛 `ConfigError`（同一个测试文件也断言了这条，
    它保证「拼错 provider 名」不会静默发到别的地方去）。
    """
    if "/" not in model:
        return "openai", model
    provider, name = model.split("/", 1)
    if provider in _REGISTRY or custom_config(provider) is not None:
        return provider, name
    raise ConfigError(
        f"未知 provider: {provider}",
        detail=f"可用: {', '.join(known_ids())}",
    )


def get_provider(model: str, settings: Settings | None = None) -> BaseProvider:
    """按模型字符串拿到对应的 provider 实例。"""
    provider_name, _ = parse_model(model)
    builtin = _REGISTRY.get(provider_name)
    if builtin is not None:
        return builtin(settings=settings)
    config = custom_config(provider_name)
    if config is None:  # pragma: no cover - parse_model 已经拦过一次
        raise ConfigError(f"未知 provider: {provider_name}")
    return CustomProvider(config, settings)


__all__ = [
    "builtin_ids",
    "custom_config",
    "get_provider",
    "is_custom",
    "known_ids",
    "parse_model",
]

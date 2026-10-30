"""模型路由：解析 `provider/model` 前缀，按 provider 名拿实例。

对应 LiteLLM 的 `get_llm_provider()`：
- 前缀决定用哪个 provider 类
- 前缀同时是价格表的键（`pricing.json` 里也必须是全名）
"""

from __future__ import annotations

from lab.core.config import Settings
from lab.core.errors import ConfigError
from lab.providers.base import BaseProvider
from lab.providers.deepseek import DeepSeekProvider
from lab.providers.mock import MockProvider
from lab.providers.openai_compat import OpenAICompatProvider

_REGISTRY: dict[str, type[BaseProvider]] = {
    "deepseek": DeepSeekProvider,
    "openai": OpenAICompatProvider,
    "mock": MockProvider,
}


def parse_model(model: str) -> tuple[str, str]:
    """'deepseek/deepseek-flash' -> ('deepseek', 'deepseek-flash')。"""
    if "/" not in model:
        return "openai", model
    provider, name = model.split("/", 1)
    if provider not in _REGISTRY:
        raise ConfigError(
            f"未知 provider: {provider}",
            detail=f"可用: {', '.join(sorted(_REGISTRY))}",
        )
    return provider, name


def get_provider(model: str, settings: Settings | None = None) -> BaseProvider:
    """按模型字符串拿到对应的 provider 实例。"""
    provider_name, _ = parse_model(model)
    return _REGISTRY[provider_name](settings=settings)

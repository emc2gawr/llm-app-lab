"""模型路由：解析 `provider/model` 前缀，按 provider 名拿实例。

对应 LiteLLM 的 `get_llm_provider()`：
- 前缀决定用哪个 provider 类
- 前缀同时是价格表的键（`pricing.json` 里也必须是全名）

W12 起**真实模型全部来自运行期 provider**：用户在 Web UI 里添加一个 OpenAI 兼容
服务，它的 id 就变成新的合法前缀（`acme-gateway/gpt-4o-mini`）。内置只剩 `mock`，
查找顺序仍是**内置优先、运行期其次**——内置名在 `store.RESERVED_IDS` 里被禁止占用，
两边不会真的撞上；先查内置能让 `mock` 永远可用，不依赖运行期文件的状态。
"""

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

#: 内置 provider。W12 之后只剩 `mock`：真实模型一律由用户在设置页添加
#: （`data/providers.json`），我们不再替用户预置 deepseek / openai 的地址与密钥 ——
#: 预置意味着「默认就有一家厂商」，而这个项目现在的主张是「你自己带 API」。
#: `mock` 留着是因为评测与单测需要一个不发网络、行为确定的 provider。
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
    """'acme/gpt-4o-mini' -> ('acme', 'gpt-4o-mini')。

    两条拒绝规则（都是 W12 收紧的）：

    - **没有前缀直接报错**。旧行为是默认 `openai` 并回落到 `.env` 里的 key；
      `.env` 已经没有 key 了，再默认成谁都是猜 —— 猜错的表现是「请求发到了一台
      用户没指定的服务器」，比报错难查得多。
    - **前缀既不是内置也不是运行期自定义**时抛 `ConfigError`：拼错 provider 名
      绝不能静默发到别的地方去。
    """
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
    """按 `config.protocol` 选协议实现。

    这是**唯一**一处「协议名 → 类」的映射：路由层、客户端、发现模型的接口都
    不需要知道有哪些协议，只认 `store.SUPPORTED_PROTOCOLS` 这个白名单。
    新增协议 = 加一个类 + 在这里加一行，别的地方一行都不用改。
    """
    if config.protocol == PROTOCOL_ANTHROPIC:
        return AnthropicProvider(config, settings)
    # 未知协议走 OpenAI 兼容：`ProviderConfig.validate()` 已经拦过不合法的值，
    # 走到这里只剩「未来新增、旧代码还没更新」这一种可能，用兼容协议兜底比 500 好。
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

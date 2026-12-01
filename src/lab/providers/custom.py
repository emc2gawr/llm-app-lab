"""运行期创建的自定义 provider：复用 `OpenAICompatProvider`，只把 name / base_url / api_key 换成实例属性。"""

from __future__ import annotations

from lab.core.config import Settings
from lab.providers.openai_compat import OpenAICompatProvider
from lab.providers.store import ProviderConfig


class CustomProvider(OpenAICompatProvider):
    """按 `ProviderConfig` 构造的 OpenAI 兼容 provider（`name` 取 `config.id`）。"""

    def __init__(
        self,
        config: ProviderConfig,
        settings: Settings | None = None,
    ) -> None:
        super().__init__(
            settings,
            base_url=config.base_url,
            # 空密钥仍发占位符：有些自部署网关要求这个头存在、但不看内容。
            api_key=config.api_key or "not-required",
        )
        self.name = config.id
        self.provider_id = config.id
        self.protocol = config.protocol
        self.models = list(config.models)


__all__ = ["CustomProvider"]

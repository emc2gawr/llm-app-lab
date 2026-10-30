"""DeepSeek provider：继承 OpenAICompatProvider，只覆盖差异。

差异点（对应 LiteLLM 的 DeepSeekChatConfig 做法）：
- 默认 base_url 是 https://api.deepseek.com
- 默认关闭思考模式（thinking={"type": "disabled"}），省 token、省延迟
"""

from __future__ import annotations

from typing import Any

from lab.core.config import Settings
from lab.providers.base import LLMRequest
from lab.providers.openai_compat import OpenAICompatProvider


class DeepSeekProvider(OpenAICompatProvider):
    name = "deepseek"
    default_base_url = "https://api.deepseek.com"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
    ) -> None:
        super().__init__(
            settings,
            base_url=base_url or "https://api.deepseek.com",
            api_key=api_key,
        )

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        url, headers, body = super().build_request(req)
        body.setdefault("thinking", {"type": "disabled"})
        return url, headers, body

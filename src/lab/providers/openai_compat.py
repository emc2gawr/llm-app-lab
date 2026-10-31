"""OpenAI 兼容协议 provider。

大部分厂商（DeepSeek、Moonshot、Qwen、vLLM…）都提供 `/chat/completions` 接口，
请求/响应格式和 OpenAI 一致。差异通常只有 base_url、api_key 和少量字段，
所以这一层就足够覆盖大多数场景——这就是 LiteLLM「95% 复用父类」的简化版。
"""

from __future__ import annotations

from typing import Any

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse


class OpenAICompatProvider(BaseProvider):
    name = "openai"
    default_base_url = "https://api.openai.com/v1"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
    ) -> None:
        super().__init__(settings)
        self.base_url = (base_url or self.settings.llm_base_url or self.default_base_url).rstrip(
            "/"
        )
        self.api_key = api_key or self.settings.llm_api_key.get_secret_value()

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        # model 字符串可能是 "deepseek/deepseek-flash"，发给厂商的只能是没有前缀的名字
        model = req.model.split("/", 1)[1] if "/" in req.model else req.model
        body: dict[str, Any] = {
            "model": model,
            "messages": req.messages,
            "temperature": req.temperature,
            "stream": req.stream,
        }
        if req.max_tokens is not None:
            body["max_tokens"] = req.max_tokens
        # JSON mode：让模型必须返回一个合法 JSON 对象（不是 Markdown 代码块）。
        # 这是「请求侧」的约束；响应侧还要用 Pydantic 再校验一次，双保险。
        if req.response_format is not None:
            body["response_format"] = req.response_format
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        return f"{self.base_url}/chat/completions", headers, body

    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        choice = data["choices"][0]
        content = choice["message"].get("content") or ""
        usage_raw = data.get("usage") or {}
        payload_usage = Usage(
            prompt_tokens=int(usage_raw.get("prompt_tokens") or 0),
            completion_tokens=int(usage_raw.get("completion_tokens") or 0),
            # DeepSeek 用 prompt_cache_hit_tokens 表示命中缓存的输入 token
            cached_tokens=int(usage_raw.get("prompt_cache_hit_tokens") or 0),
        )
        return LLMResponse(
            content=content,
            model=data.get("model", req.model),
            provider=self.name,
            usage=payload_usage,
            raw=data,
        )

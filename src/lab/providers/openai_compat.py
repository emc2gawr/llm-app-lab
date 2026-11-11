"""OpenAI 兼容协议 provider。

大部分厂商（DeepSeek、Moonshot、Qwen、vLLM…）都提供 `/chat/completions` 接口，
请求/响应格式和 OpenAI 一致。差异通常只有 base_url、api_key 和少量字段，
所以这一层就足够覆盖大多数场景——这就是 LiteLLM「95% 复用父类」的简化版。
"""

from __future__ import annotations

import json
from typing import Any

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import ProviderServerError
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse, ToolCall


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
        # W7：工具清单必须显式透传。上面 body 是**逐键白名单**，漏了这一行
        # `tools` 会被静默丢掉——模型从此永远不调用工具，而熔断/重试/账本
        # 全都正常，是最难定位的一类故障。
        if req.tools is not None:
            body["tools"] = req.tools
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        return f"{self.base_url}/chat/completions", headers, body

    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        # 用 `.get` 链而不是 `data["choices"][0]`：本方法在
        # `BaseProvider.complete` 的 try/except 之外，裸 KeyError 会变成 500——
        # 既不会降级到下一个部署，也不会记熔断。畸形响应要当成可降级的
        # 上游故障，这样 `FallbackChain` 才有机会救回来。
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderServerError("上游响应缺少 choices", detail=_preview(data))
        first = choices[0]
        choice = first if isinstance(first, dict) else {}
        message = choice.get("message")
        if not isinstance(message, dict):
            raise ProviderServerError("上游响应缺少 message", detail=_preview(data))
        content = message.get("content") or ""
        usage_raw = data.get("usage") or {}
        payload_usage = Usage(
            prompt_tokens=int(usage_raw.get("prompt_tokens") or 0),
            completion_tokens=int(usage_raw.get("completion_tokens") or 0),
            # DeepSeek 用 prompt_cache_hit_tokens 表示命中缓存的输入 token
            cached_tokens=int(usage_raw.get("prompt_cache_hit_tokens") or 0),
        )
        finish_reason = choice.get("finish_reason")
        return LLMResponse(
            content=content,
            model=data.get("model", req.model),
            provider=self.name,
            usage=payload_usage,
            raw=data,
            tool_calls=_parse_tool_calls(message.get("tool_calls")),
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
        )


def _preview(data: dict[str, Any], limit: int = 200) -> str:
    """截断原始响应塞进错误 detail：完整响应会把日志淹没。"""
    return json.dumps(data, ensure_ascii=False, default=str)[:limit]


def _parse_tool_calls(raw: Any) -> list[ToolCall] | None:
    """把上游 `message.tool_calls` 翻译成统一结构；没有就返回 None。

    单条脏数据（缺 function / 缺 name / 不是 dict）只跳过它，不让整个响应
    变成 500：能救回来的响应比干净地失败更有用。
    """
    if not isinstance(raw, list) or not raw:
        return None
    calls: list[ToolCall] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        function = item.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        if not isinstance(name, str) or not name:
            continue
        arguments = function.get("arguments")
        calls.append(
            ToolCall(
                id=str(item.get("id") or ""),
                name=name,
                # 模型偶尔直接给对象而不是 JSON 字符串，统一成字符串
                arguments=(
                    arguments
                    if isinstance(arguments, str)
                    else json.dumps(arguments, ensure_ascii=False)
                ),
            )
        )
    return calls or None

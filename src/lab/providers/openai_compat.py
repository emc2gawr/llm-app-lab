"""OpenAI 兼容协议 provider：`POST {base}/chat/completions`，覆盖 DeepSeek / vLLM / 中转站等。"""

from __future__ import annotations

import json
from typing import Any

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import ContextWindowExceeded, ProviderServerError
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse, ToolCall


class OpenAICompatProvider(BaseProvider):
    name = "openai"
    default_base_url = "https://api.openai.com/v1"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        base_url: str,
        api_key: str | None = None,
    ) -> None:
        super().__init__(settings)
        # `base_url` / `api_key` 是必填显式参数，不回落 `.env`：回落曾把我们的 key 发到用户手填的地址。
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or ""

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        # 发给厂商的只能是没有前缀的模型名
        model = req.model.split("/", 1)[1] if "/" in req.model else req.model
        body: dict[str, Any] = {
            "model": model,
            "messages": req.messages,
            "temperature": req.temperature,
            "stream": req.stream,
        }
        if req.max_tokens is not None:
            body["max_tokens"] = req.max_tokens
        # JSON mode：只约束请求侧；响应侧仍要用 Pydantic 再校验一次。
        if req.response_format is not None:
            body["response_format"] = req.response_format
        # 上面的 body 是逐键白名单：漏了 `tools` 会被静默丢掉，模型从此永不调用工具。
        if req.tools is not None:
            body["tools"] = req.tools
        # 只有明确要关才发这个字段：不认它的厂商会 400/422，
        # 由 `BaseProvider._post_json` / `complete_stream` 摘掉字段重试一次。
        if req.thinking is False:
            body["thinking"] = {"type": "disabled"}
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        return f"{self.base_url}/chat/completions", headers, body

    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        # 本方法在 `complete` 的 try 之外：畸形响应要当成可降级的上游故障抛出去，
        # 裸 KeyError 会变成 500，既不会降级到下一个部署也不记熔断。
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderServerError("上游响应缺少 choices", detail=_preview(data))
        first = choices[0]
        choice = first if isinstance(first, dict) else {}
        message = choice.get("message")
        if not isinstance(message, dict):
            raise ProviderServerError("上游响应缺少 message", detail=_preview(data))
        content = message.get("content") or ""
        # 思考链；取不到就是空串（不是所有上游都给）。
        reasoning_raw = message.get("reasoning_content")
        reasoning = reasoning_raw if isinstance(reasoning_raw, str) else ""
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
            reasoning=reasoning,
            model=data.get("model", req.model),
            provider=self.name,
            usage=payload_usage,
            raw=data,
            tool_calls=_parse_tool_calls(message.get("tool_calls")),
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
        )


#: 上游「输入太长」类错误的特征词，全部小写比较。
#:
#: 覆盖各家实际说法：OpenAI `context_length_exceeded` / `maximum context length`、
#: DeepSeek `context length`、vLLM `maximum model length`、LM Studio `context window`、
#: Anthropic 风格 `prompt is too long`、智谱 `tokens exceed`、部分网关 `too many tokens`。
#:
#: 只匹配这些词是**有意的宽松**：多识别一次只多压一次历史，压完还 400 会带着原始
#: detail 抛出去；漏识别则整轮任务直接失败。
_OVERFLOW_MARKERS: tuple[str, ...] = (
    "context_length_exceeded",
    "context length",
    "context_length",
    "context window",
    "maximum context",
    "max context",
    "maximum model length",
    "model length",
    "too many tokens",
    "too long",
    "tokens exceed",
    "exceeds the maximum",
    "request too large",
)


def classify_status(status: int, body: str, *, request_url: str = "") -> None:
    """上游返回非 2xx 时认出「输入超窗」并抛 `ContextWindowExceeded`；只在 400/413 上判定。"""
    # 500 是上游崩了、429 是限流，算成超窗会让压缩逻辑在无关故障上狂烧预算。
    if status not in (400, 413):
        return
    # 不在 `retry_on` 里：超窗重试只是延迟失败，要立刻交给循环层做压缩重试。
    lowered = body.lower()
    if not any(marker in lowered for marker in _OVERFLOW_MARKERS):
        return
    raise ContextWindowExceeded(
        "输入超过模型的上下文窗口",
        detail=f"{body[:500]}" if body else f"HTTP {status}",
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

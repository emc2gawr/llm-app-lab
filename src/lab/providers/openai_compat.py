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
        # W12：`base_url` / `api_key` 变成**必填显式参数**，不再回落到 `.env`。
        # 那条回落曾经是串号的来源（自定义 provider 漏传 api_key 就会把我们的 key
        # 发到用户手填的地址上）。现在没有 `.env` 可回落，这个类的职责也变单纯了：
        # 只负责把「一个地址 + 一个密钥」翻译成 HTTP 请求。
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or ""

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        # model 字符串可能是 "acme/gpt-4o-mini"，发给厂商的只能是没有前缀的名字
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
        # 关思考：DeepSeek 一类推理模型默认先想后答，`{"type": "disabled"}`
        # 能把这段省掉（首字快 0.5–1.5 秒，token 也少）。
        # 只有明确要关的时候才发这个字段：不认它的厂商会 400/422，
        # 由 `BaseProvider._post_json` / `complete_stream` 摘掉字段重试一次。
        if req.thinking is False:
            body["thinking"] = {"type": "disabled"}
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
        # 推理模型的思考链。取不到就是空串：不是所有上游都给，
        # 便宜模型/本地推理服务通常没有这个字段。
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
#: 覆盖各家实际用的说法（都是运行时实测/文档里出现过的原文）：
#: OpenAI `context_length_exceeded` / `maximum context length`、
#: DeepSeek `context length`、vLLM `maximum model length`、
#: LM Studio `context window`、Anthropic 风格 `prompt is too long`、
#: 智谱 `tokens exceed`、部分网关直接说 `too many tokens`。
#:
#: 只匹配这些词是**有意的宽松**：多识别一次（把普通 400 当超窗）的代价是
#: 多压一次历史 —— 压完还是 400，那条 400 会带着原始 detail 抛出去，用户照样
#: 能看到真正的原因；而漏识别的代价是整轮任务直接失败，模型连「我该少说点」
#: 都来不及。顺序上先宽松地救，救不了再如实报错。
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
    """上游返回非 2xx 时，从状态码 + 响应体里认出「输入超窗」。

    **只在 400/413 上判定**：超窗在各家的实现里都是这两个码之一
    （OpenAI 400、vLLM 400、部分网关 413）。别的码不猜 —— 500 是上游自己崩了，
    429 是限流，把它们也算超窗会让压缩逻辑在无关故障上狂烧预算。

    认出来就抛 `ContextWindowExceeded`（带原始 body 前 500 字进 detail，
    排查时能直接看到上游原话）。认不出来返回 `None`，调用方照常映射成
    `ProviderServerError` / `ProviderError`。

    为什么不复用 `ProviderServerError`：那个会被 `RetryPolicy` 重试三次
    （`retry_on` 里有它），而超窗重试一百次也是同样的超长输入，只是把
    失败延迟了 1.5 秒。`ContextWindowExceeded` 不在 `retry_on` 里，会立刻抛给
    循环层去做压缩重试 —— 那才是唯一有效的动作。
    """
    if status not in (400, 413):
        return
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

"""Anthropic Messages 协议 provider（`anthropic-messages`）。
与 OpenAI 兼容协议在请求体、消息体、流式事件三处结构不同，差异在各翻译函数旁注明。
不支持图片 / 文档这类多模态内容块。"""

from __future__ import annotations

import json
from typing import Any

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import ProviderServerError
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse, ToolCall
from lab.providers.store import ProviderConfig

#: 协议版本头，Anthropic 要求每次请求显式带上；值不随模型变化，不做成配置项。
ANTHROPIC_VERSION = "2023-06-01"

#: Anthropic 的 `max_tokens` **必填**（OpenAI 里可选），缺了直接 400。
DEFAULT_MAX_TOKENS = 4096

#: Anthropic 的 `stop_reason` → 统一 `finish_reason`；未列出的值原样透传，
#: 别折叠成 "stop"（那会让「被截断」看起来像「正常说完」）。
_STOP_REASON_MAP = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}

#: Anthropic 没有 `response_format`，只能在 system 里说一句；尽力而为，调用方仍要校验。
_JSON_MODE_INSTRUCTION = "只输出一个 JSON 对象，不要 Markdown 代码块，不要任何解释文字。"


class AnthropicProvider(BaseProvider):
    """按 `ProviderConfig` 构造的 Anthropic Messages provider。"""

    name = "anthropic"
    protocol = "anthropic-messages"

    def __init__(
        self,
        config: ProviderConfig,
        settings: Settings | None = None,
    ) -> None:
        super().__init__(settings)
        # 名字、地址、密钥都来自配置文件，不回落 `.env`。
        self.name = config.id
        self.provider_id = config.id
        self.base_url = config.base_url.rstrip("/")
        # 空密钥仍发占位符：有些自建网关要求 `x-api-key` 头存在但不校验内容。
        self.api_key = config.api_key or "not-required"
        self.models = list(config.models)

    def messages_url(self) -> str:
        """拼 `{base}/v1/messages`；`base_url` 可能已带 `/v1`，不能无脑再拼一层。"""
        if self.base_url.endswith("/v1"):
            return f"{self.base_url}/messages"
        return f"{self.base_url}/v1/messages"

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        # model 里可能带 provider 前缀（`acme/claude-...`），上游只认后半段
        model = req.model.split("/", 1)[1] if "/" in req.model else req.model
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": req.max_tokens or DEFAULT_MAX_TOKENS,
            # Anthropic 只接受 0–1（统一请求允许到 2），夹一下而不是报错。
            "temperature": min(max(req.temperature, 0.0), 1.0),
            "messages": _to_messages(req.messages),
            "stream": req.stream,
        }
        system = _system_prompt(req)
        if system:
            body["system"] = system
        tools = _to_tools(req.tools)
        if tools:
            body["tools"] = tools
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        return self.messages_url(), headers, body

    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        # 本方法在 `complete` 的 try 之外：裸 KeyError 会变成 500，既不会降级也不记熔断。
        blocks = data.get("content")
        if not isinstance(blocks, list):
            raise ProviderServerError("上游响应缺少 content", detail=_preview(data))
        texts: list[str] = []
        calls: list[ToolCall] = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text":
                text = block.get("text")
                if isinstance(text, str):
                    texts.append(text)
            elif kind == "tool_use":
                name = block.get("name")
                if not isinstance(name, str) or not name:
                    continue
                calls.append(
                    ToolCall(
                        id=str(block.get("id") or ""),
                        name=name,
                        # 统一层要原始 JSON 字符串（交给上层 repair），把 `input` 序列化回去。
                        arguments=json.dumps(block.get("input") or {}, ensure_ascii=False),
                    )
                )
        stop_reason = data.get("stop_reason")
        finish_reason = (
            _STOP_REASON_MAP.get(stop_reason, stop_reason) if isinstance(stop_reason, str) else None
        )
        return LLMResponse(
            content="".join(texts),
            model=str(data.get("model") or req.model),
            provider=self.name,
            usage=_usage_from(data.get("usage")),
            raw=data,
            tool_calls=calls or None,
            finish_reason=finish_reason,
        )

    def parse_stream_chunk(self, data: dict[str, Any], req: LLMRequest) -> str | None:
        """把一条 SSE 数据翻成文本增量：`content_block_start` / `content_block_delta` 的文本，其余帧忽略。"""
        kind = data.get("type")
        if kind == "content_block_start":
            block = data.get("content_block")
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                return text if isinstance(text, str) else None
            return None
        if kind != "content_block_delta":
            return None
        delta = data.get("delta")
        if not isinstance(delta, dict) or delta.get("type") != "text_delta":
            return None
        text = delta.get("text")
        return text if isinstance(text, str) else None

    def parse_stream_usage(self, data: dict[str, Any], req: LLMRequest) -> Usage | None:
        """用量分两帧到：`message_start` 给输入，`message_delta` 给输出。"""
        kind = data.get("type")
        if kind == "message_start":
            message = data.get("message")
            usage = message.get("usage") if isinstance(message, dict) else None
            return _usage_from(usage) if isinstance(usage, dict) else None
        if kind == "message_delta":
            usage = data.get("usage")
            if isinstance(usage, dict) and "output_tokens" in usage:
                return Usage(
                    prompt_tokens=0,
                    completion_tokens=_int_or_zero(usage.get("output_tokens")),
                )
            return None
        return None

    def merge_stream_usage(self, accumulated: Usage | None, chunk: Usage) -> Usage:
        """把两帧 usage 拼起来：输入取非零、输出取 max、cached 夹在 prompt 之内。"""
        if accumulated is None:
            return chunk
        # 输入取非零：`message_delta` 给 0，覆盖会把输入量清成 0。
        prompt = chunk.prompt_tokens or accumulated.prompt_tokens
        # 输出取 max：`message_start` 的 `output_tokens` 是开局值，`message_delta` 才是最终值。
        completion = max(chunk.completion_tokens, accumulated.completion_tokens)
        cached = min(max(chunk.cached_tokens, accumulated.cached_tokens), prompt)
        return Usage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            cached_tokens=cached,
        )


def _to_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """OpenAI 风格消息 → Anthropic 风格消息。

    `system` 提到顶层；`role="tool"` 变成 user 消息里的 `tool_result` 块；
    `assistant.tool_calls` 展开成 `tool_use` 块。这些形状写错上游直接 400。
    Anthropic 要求 user/assistant 严格交替且文本块非空：同角色相邻合并，空内容跳过。
    """
    out: list[dict[str, Any]] = []

    def append(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            return
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
            return
        out.append({"role": role, "content": blocks})

    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "system":
            # 位置无关：system 一律提到顶层，这里跳过
            continue
        if role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": str(message.get("tool_call_id") or ""),
                "content": _text_of(message.get("content")),
            }
            append("user", [block])
            continue
        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            text = _text_of(message.get("content"))
            if text:
                blocks.append({"type": "text", "text": text})
            for call in message.get("tool_calls") or ():
                if not isinstance(call, dict):
                    continue
                function = call.get("function")
                if not isinstance(function, dict):
                    continue
                name = function.get("name")
                if not isinstance(name, str) or not name:
                    continue
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(call.get("id") or ""),
                        "name": name,
                        "input": _tool_input(function.get("arguments")),
                    }
                )
            append("assistant", blocks)
            continue
        # 其余一律当 user（未知 role 静默当用户，比整轮失败有用）
        text = _text_of(message.get("content"))
        if text:
            append("user", [{"type": "text", "text": text}])
    return out


def _system_prompt(req: LLMRequest) -> str:
    """收集 system 消息 + JSON 模式的替代指令。"""
    parts: list[str] = []
    for message in req.messages:
        if not isinstance(message, dict) or message.get("role") != "system":
            continue
        text = _text_of(message.get("content"))
        if text:
            parts.append(text)
    if req.response_format is not None:
        parts.append(_json_instruction(req.response_format))
    return "\n\n".join(parts)


def _json_instruction(response_format: dict[str, Any]) -> str:
    """把 OpenAI 的 `response_format` 翻成一句 system 指令。"""
    schema = response_format.get("json_schema")
    if isinstance(schema, dict):
        inner = schema.get("schema")
        if isinstance(inner, dict):
            return (
                f"{_JSON_MODE_INSTRUCTION}\n"
                f"必须符合这个 JSON Schema：{json.dumps(inner, ensure_ascii=False)[:2000]}"
            )
    return _JSON_MODE_INSTRUCTION


def _to_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """OpenAI 的 `tools` 数组 → Anthropic 的工具定义。

    `function.parameters` 变成 `input_schema`；无参工具给空对象 schema（缺了上游 400）。
    """
    if not tools:
        return []
    converted: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        if not isinstance(name, str) or not name:
            continue
        item: dict[str, Any] = {"name": name}
        description = function.get("description")
        if isinstance(description, str) and description:
            item["description"] = description
        parameters = function.get("parameters")
        item["input_schema"] = (
            parameters if isinstance(parameters, dict) else {"type": "object", "properties": {}}
        )
        converted.append(item)
    return converted


def _tool_input(arguments: Any) -> dict[str, Any]:
    """`tool_calls[*].function.arguments`（JSON 字符串）→ `input` 对象。

    坏 JSON 返回 `{}` 而不是抛异常：工具层要拿错误喂回模型自纠错，别在发送请求阶段打断整轮。
    """
    if isinstance(arguments, dict):
        return arguments
    text = arguments.strip() if isinstance(arguments, str) else ""
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def _text_of(content: Any) -> str:
    """消息内容 → 纯文本。字符串直接用，内容块数组按 `text` 拼。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "".join(parts)
    return ""


def _usage_from(raw: Any) -> Usage:
    """Anthropic 的 usage → 统一 `Usage`。

    `input_tokens` 不含缓存：`prompt_tokens` = input + cache_read + cache_creation；
    `cached_tokens` 只算 `cache_read_input_tokens`（写缓存按普通输入计价）。
    """
    usage = raw if isinstance(raw, dict) else {}
    # 夹到非负：`Usage.__post_init__` 见负数就 ValueError，而这里在 `complete()` 的 try 之外。
    input_tokens = max(0, _int_or_zero(usage.get("input_tokens")))
    cache_read = max(0, _int_or_zero(usage.get("cache_read_input_tokens")))
    cache_write = max(0, _int_or_zero(usage.get("cache_creation_input_tokens")))
    prompt = input_tokens + cache_read + cache_write
    return Usage(
        prompt_tokens=prompt,
        completion_tokens=_int_or_zero(usage.get("output_tokens")),
        cached_tokens=min(cache_read, prompt),
    )


def _int_or_zero(value: Any) -> int:
    """宽松转 int：上游偶尔给字符串或 None，别让脏字段把整个响应打断。"""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def _preview(data: dict[str, Any], limit: int = 200) -> str:
    """截断原始响应塞进错误 detail：完整响应会把日志淹没。"""
    return json.dumps(data, ensure_ascii=False, default=str)[:limit]


__all__ = ["ANTHROPIC_VERSION", "DEFAULT_MAX_TOKENS", "AnthropicProvider"]

"""W12 三期：Anthropic Messages 协议 provider（`anthropic-messages`）。

为什么是**另一个类**，而不是在 `CustomProvider` 里 if/else：两种协议在三个地方
结构上不同 ——

1. **请求体**：`system` 是顶层字段（不是 messages 里的一条）、`tools` 用
   `input_schema`（不是 `function.parameters`）、`max_tokens` **必填**；
2. **消息体**：工具结果要变成 `user` 消息里的 `tool_result` 内容块，助手的
   工具调用要变成 `tool_use` 内容块 —— OpenAI 那套 `role="tool"` / `tool_calls`
   字段在这里不存在；
3. **流式事件**：文本在 `content_block_delta` 的 `delta.text` 里，用量分两帧
   到（`message_start` 给输入、`message_delta` 给输出）。

塞进一个类会让两个翻译方法各自长出一棵 if/else，改任何一条协议都会碰到
另一条的测试。复用点只有一个，而且是最值钱的那一个：模板方法（发请求、计时、
异常映射、算成本、SSE 逐行读）全部留在 `BaseProvider`，这里只填四件翻译的事。

**不支持的输入**：图片 / 文档这类多模态内容块。`LLMRequest` 目前只会有文本
（RAG 检索到的片段也是文本），等真需要时再按内容块类型逐个翻译 —— 提前写一个
从没跑过的图片分支，只会让 `content` 的类型判断更难读。
"""

from __future__ import annotations

import json
from typing import Any

from lab.core.config import Settings
from lab.core.cost import Usage
from lab.core.errors import ProviderServerError
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse, ToolCall
from lab.providers.store import ProviderConfig

#: 协议版本头。Anthropic 要求每次请求显式带上；值不随模型变化，
#: 所以不放配置项（放配置只会多一个能写错的地方）。
ANTHROPIC_VERSION = "2023-06-01"

#: Anthropic 的 `max_tokens` 是**必填**（OpenAI 里可选），缺了直接 400。
#: 调用方没指定时给这个默认值：够一次普通回答 + 一段结构化输出。
DEFAULT_MAX_TOKENS = 4096

#: Anthropic 的 `stop_reason` → 我们统一的 `finish_reason` 词表。
#: 没列出来的值原样透传 —— 新增停止原因时宁可让它出现在日志里，
#: 也不要悄悄折叠成 "stop"（那会让「被截断」看起来像「正常说完」）。
_STOP_REASON_MAP = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}

#: JSON 模式的替代实现。Anthropic 没有 `response_format`，只能在 system 里
#: 说一句。**这是尽力而为**：模型仍可能包一层 Markdown，所以调用方那侧的
#: Pydantic 校验一条都不能省（原本 OpenAI 的 JSON mode 也还是要校验）。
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
        # 与 `CustomProvider` 同样的三件事：名字、地址、密钥都来自配置文件，
        # 不回落 `.env`（W12 之后 `.env` 里已经没有模型与密钥了）。
        self.name = config.id
        self.provider_id = config.id
        self.base_url = config.base_url.rstrip("/")
        # 空密钥仍发占位符：有些自建网关要求 `x-api-key` 头存在但不校验内容，
        # 少发反而被拒。与 `CustomProvider` 的策略保持一致。
        self.api_key = config.api_key or "not-required"
        self.models = list(config.models)

    # ------------------------------------------------------------ 请求侧

    def messages_url(self) -> str:
        """拼 `{base}/v1/messages`。

        `base_url` 用户可能填 `https://api.anthropic.com`，也可能填
        `https://api.anthropic.com/v1`（和 OpenAI 兼容那边一致的直觉）。
        两种都要能用，所以按结尾判断，**不能无脑拼 `/v1`** —— 那会得到
        `/v1/v1/messages`，报错信息还看不出是拼接问题。
        """
        if self.base_url.endswith("/v1"):
            return f"{self.base_url}/messages"
        return f"{self.base_url}/v1/messages"

    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        # model 里可能带 provider 前缀（`acme/claude-...`），上游只认后半段
        model = req.model.split("/", 1)[1] if "/" in req.model else req.model
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": req.max_tokens or DEFAULT_MAX_TOKENS,
            # Anthropic 只接受 0–1，而统一请求允许到 2（OpenAI 的上限）。
            # 夹一下而不是报错：一个「更确定一点」的请求不该整轮失败。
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

    # ------------------------------------------------------------ 响应侧

    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        # 与 OpenAI 兼容那边同样的理由：本方法在 `complete` 的 try/except 之外，
        # 裸 KeyError 会变成 500，既不会降级也不记熔断。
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
                        # 统一层要的是**原始 JSON 字符串**（交给上层 repair），
                        # 这里把 `input` 对象序列化回去。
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

    # ------------------------------------------------------------ 流式

    def parse_stream_chunk(self, data: dict[str, Any], req: LLMRequest) -> str | None:
        """把一条 SSE 数据翻成文本增量。

        Anthropic 的流不是「每帧一个完整事件」，而是同一轮里三种帧交替：
        `content_block_start`（可能带一段初始文本）、`content_block_delta`
        （真正的增量）、`content_block_stop`。只认前两种里的文本，
        工具调用的 `input_json_delta` 不在这里处理 —— 流式工具调用目前
        没有调用方（agent 用的是非流式 `complete`），先不实现没跑过的代码。
        """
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
        """用量分两帧到：`message_start` 给输入，`message_delta` 给输出。

        单帧都不含完整用量，所以真正拼装发生在 `merge_stream_usage`。
        这里返回的是「这一帧知道的那部分」。
        """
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
        """把两帧 usage 拼起来。

        规则（每一半都有实际翻车场景）：

        - **输入取非零**：`message_start` 给输入、`message_delta` 给 0，
          反过来覆盖会把输入量清成 0，账单少算一大截；
        - **输出取 max**：`message_start` 里的 `output_tokens` 是**开局值**
          （通常 1），最后 `message_delta` 才是最终值；取 max 两个方向都安全；
        - **cached 夹在 prompt 之内**：`Usage.__post_init__` 会校验，脏数据
          不该把整条流打断。
        """
        if accumulated is None:
            return chunk
        prompt = chunk.prompt_tokens or accumulated.prompt_tokens
        completion = max(chunk.completion_tokens, accumulated.completion_tokens)
        cached = min(max(chunk.cached_tokens, accumulated.cached_tokens), prompt)
        return Usage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            cached_tokens=cached,
        )


# ---------------------------------------------------------------- 翻译工具


def _to_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """OpenAI 风格消息 → Anthropic 风格消息。

    三处必须改，每一处都是上游会直接 400 的硬约束：

    1. `system` 不能出现在 messages 里（要提到顶层，见 `_system_prompt`）；
    2. `role="tool"` 不存在，工具结果要变成**下一条 user 消息**里的
       `{"type":"tool_result"}` 内容块；
    3. `assistant.tool_calls` 要展开成 `{"type":"tool_use"}` 内容块。

    另外做两件「保命」的事：

    - **连续同角色合并**：Anthropic 要求 user/assistant 严格交替。我们的历史里
      出现连续同角色是可能的（压缩摘要后重放、两条 tool 结果），合并内容块
      比丢消息安全。
    - **空内容跳过**：`{"type":"text","text":""}` 会被拒（"text blocks must be
      non-empty"），空消息直接不产出。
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

    OpenAI：`{"type":"function","function":{"name","description","parameters"}}`
    Anthropic：`{"name","description","input_schema"}`

    没有 `parameters` 的工具（无参工具）给一个空对象 schema —— 缺
    `input_schema` 会被上游 400，而「无参」本身是合法需求。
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

    坏 JSON 返回 `{}` 而不是抛异常：模型偶尔给坏 JSON 是**已知情况**，工具层
    本来就要拿错误信息喂回去让它自纠错。在这里抛会让整轮在「发送请求」阶段
    就失败，连自纠错的机会都没有。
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

    Anthropic 的 `input_tokens` **不含**缓存部分：命中缓存的输入记在
    `cache_read_input_tokens`，写入缓存的那部分记在
    `cache_creation_input_tokens`。我们的 `Usage.prompt_tokens` 语义是
    「输入总量」，所以三者相加；`cached_tokens` 只算真的读过缓存的那部分
    （写缓存仍按普通输入计价）。
    """
    usage = raw if isinstance(raw, dict) else {}
    # 夹到非负：`Usage.__post_init__` 见到负数直接 ValueError，而这里在
    # `complete()` 的 try 之外，一个脏字段会把整条请求变成 500。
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

"""Provider 抽象层：统一请求/响应结构，各厂商只实现请求拼装与响应翻译。
发请求、计时、异常映射、成本计算由 `complete` / `complete_stream` 模板方法统一处理。"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx

from lab.core.config import Settings, get_settings
from lab.core.cost import Usage, try_estimate_cost
from lab.core.errors import (
    ProviderConnectionError,
    ProviderError,
    ProviderServerError,
    ProviderTimeoutError,
    RateLimitError,
)


@dataclass
class LLMRequest:
    """统一的调用请求：所有 provider 都接收这个结构。"""

    # 工具调用轮的消息会带 `tool_calls`（对象数组）或 `tool_call_id`，所以不是纯 str。
    messages: list[dict[str, Any]]
    model: str
    temperature: float = 0.7
    max_tokens: int | None = None
    stream: bool = False
    # OpenAI 兼容的 structured output 开关，例如 {"type": "json_object"}。
    response_format: dict[str, Any] | None = None
    # Function Calling 的工具清单（OpenAI 的 `tools` 数组）；不传 = 不带工具。
    tools: list[dict[str, Any]] | None = None
    # 是否让模型思考：None = 不发字段；False = 请求上游关闭；True = 不额外发字段
    # （推理模型默认就在思考，非推理模型收到 {"type": "enabled"} 反而可能报错）。
    thinking: bool | None = None


class StreamPiece(str):
    """流式输出的一片内容：正文放在本体，思考内容在 `.reasoning`；继承 `str` 保住 `Iterator[str]` 契约。"""

    reasoning: str

    def __new__(cls, text: str = "", reasoning: str = "") -> StreamPiece:
        piece = super().__new__(cls, text)
        piece.reasoning = reasoning
        return piece


@dataclass(frozen=True)
class ToolCall:
    """模型请求的一次工具调用。`arguments` 保留原始 JSON 字符串，解析与 repair 交给上层。"""

    id: str
    name: str
    arguments: str


@dataclass
class LLMResponse:
    """统一的调用结果：所有 provider 都返回这个结构。"""

    content: str
    model: str
    provider: str
    usage: Usage
    cost_usd: float = 0.0
    latency_ms: int = 0
    raw: dict[str, Any] | None = None
    # 可能一次多个，调用方必须全部执行并逐一回填 `tool_call_id`——少回填一个上游会 400。
    tool_calls: list[ToolCall] | None = None
    # 上游的 `finish_reason`。不能用 `content` 是否为空判断有没有工具调用：实测会同时非空。
    finish_reason: str | None = None
    # 思考链（非流式的 `message.reasoning_content`）；空串表示上游没给。
    reasoning: str = ""


@dataclass(frozen=True)
class StreamUsage:
    """流式收尾时回传的用量；`model` 保留 provider 前缀（`estimate_cost` 用它查价格表）。"""

    usage: Usage
    model: str
    provider: str
    cost_usd: float = 0.0


# 流式用量回调：拿到就调一次；没有 usage 的厂商不会调。
UsageCallback = Callable[[StreamUsage], None]


def _raise_if_context_overflow(status: int, response: httpx.Response, url: str) -> None:
    """把 400/413 响应体交给 `classify_status` 判定；是超窗就抛出去。

    `classify_status` 属于协议层，两个模板方法都要用，而 `base` 不能反向 import 子类。
    读 body 失败（连接已断、流已被消费）就当认不出来，别把 400 变成解码错误。
    """
    try:
        body = response.text
    except Exception:  # noqa: BLE001 - 读不到 body 就当普通 400 处理
        return
    from lab.providers.openai_compat import classify_status

    classify_status(status, body, request_url=url)


def _int_or_zero(value: object) -> int:
    """宽松转 int：上游偶尔给字符串或 None，别让脏字段把整个流打断。"""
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


def _check_stream_error(data: dict[str, Any]) -> None:
    error = data.get("error")
    if error is None and data.get("type") != "error":
        return
    kind = error.get("type") if isinstance(error, dict) else None
    if kind == "rate_limit_error":
        raise RateLimitError("上游流式请求限流")
    if kind in ("overloaded_error", "api_error"):
        raise ProviderServerError("上游流式请求失败")
    raise ProviderError("上游返回了流式错误事件")


class BaseProvider(ABC):
    """所有 provider 的基类。子类只需实现两个翻译方法。"""

    name: str = "base"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    #: 上游「不认这个字段」的典型状态码。
    _REJECTED_PAYLOAD_STATUS: frozenset[int] = frozenset({400, 422})

    def _retry_body_without_thinking(
        self, status: int, body: dict[str, Any]
    ) -> dict[str, Any] | None:
        """上游不认 `thinking` 时返回去掉该字段的请求体，否则返回 None。

        provider 地址由用户配置，同一个键在别家可能直接 400/422；摘掉重试一次，避免死循环。
        """
        if status not in self._REJECTED_PAYLOAD_STATUS or "thinking" not in body:
            return None
        return {key: value for key, value in body.items() if key != "thinking"}

    def _post_json(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        """POST 一个 JSON 请求；`thinking` 被上游拒了就摘掉它重来一次。"""
        retried = False
        while True:
            try:
                with httpx.Client(timeout=self._http_timeout()) as client:
                    resp = client.post(url, headers=headers, json=body)
                    resp.raise_for_status()
                    return resp.json()
            except httpx.HTTPStatusError as exc:
                stripped = (
                    None
                    if retried
                    else self._retry_body_without_thinking(exc.response.status_code, body)
                )
                if stripped is None:
                    raise
                body = stripped
                retried = True

    def _http_timeout(self) -> httpx.Timeout:
        """连接超时与读超时分开：connect 用于握手，read 用于等上游数据。"""
        return httpx.Timeout(
            self.settings.effective_read_timeout_s,
            connect=self.settings.connect_timeout_s,
        )

    @abstractmethod
    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        """把统一请求翻译成 (url, headers, body)。必须是纯函数，不发请求。"""

    @abstractmethod
    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        """把厂商 JSON 响应翻译成统一 LLMResponse。"""

    def parse_stream_chunk(self, data: dict[str, Any], req: LLMRequest) -> str | None:
        """把 SSE data 翻译成文本增量；默认按 OpenAI 兼容的 `delta.content` 解析，协议不同时子类覆盖。"""
        choices = data.get("choices") or []
        if not choices:
            return None
        delta = choices[0].get("delta") or {}
        content = delta.get("content")
        return content if isinstance(content, str) else None

    def parse_stream_reasoning(self, data: dict[str, Any], req: LLMRequest) -> str | None:
        """从 SSE 数据里取思考增量；默认读 OpenAI 兼容的 `delta.reasoning_content`。"""
        choices = data.get("choices") or []
        if not choices:
            return None
        delta = choices[0].get("delta") or {}
        reasoning = delta.get("reasoning_content")
        return reasoning if isinstance(reasoning, str) and reasoning else None

    def complete(self, req: LLMRequest) -> LLMResponse:
        """模板方法：子类只填翻译，发请求/计时/异常/成本都在这里统一处理。"""
        url, headers, body = self.build_request(req)
        started = time.perf_counter()

        try:
            data = self._post_json(url, headers, body)
        # 注意顺序：TimeoutException 是 RequestError 的子类，必须先捕获
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("上游请求超时", detail=str(exc)) from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 429:
                raise RateLimitError("上游限流", detail=str(exc)) from exc
            if status >= 500:
                raise ProviderServerError(f"上游返回 {status}", detail=str(exc)) from exc
            # 超窗要抢在通用 ProviderError 之前认出来：处理方式是压缩历史重试，不是降级。
            _raise_if_context_overflow(status, exc.response, url)
            raise ProviderError(f"上游返回 {status}", detail=str(exc)) from exc
        except httpx.RequestError as exc:
            raise ProviderConnectionError("上游连接失败", detail=str(exc)) from exc

        response = self.parse_response(data, req)
        response.latency_ms = int((time.perf_counter() - started) * 1000)
        # 宽松计价：自定义 provider 的模型不在价格表里，成本记 0 而不是 502。
        response.cost_usd = try_estimate_cost(req.model, response.usage)[0]
        return response

    def parse_stream_usage(self, data: dict[str, Any], req: LLMRequest) -> Usage | None:
        """从 SSE 数据里取 usage；默认按 OpenAI 兼容格式（`usage` 与 `choices` 同级，最后一帧）。"""
        raw = data.get("usage")
        if not isinstance(raw, dict):
            return None
        prompt_tokens = _int_or_zero(raw.get("prompt_tokens"))
        completion_tokens = _int_or_zero(raw.get("completion_tokens"))
        # DeepSeek 用 prompt_cache_hit_tokens；OpenAI 用 prompt_tokens_details.cached_tokens
        cached_tokens = _int_or_zero(raw.get("prompt_cache_hit_tokens"))
        if not cached_tokens:
            details = raw.get("prompt_tokens_details")
            if isinstance(details, dict):
                cached_tokens = _int_or_zero(details.get("cached_tokens"))
        # Usage 构造时会校验 cached <= prompt；先夹一下，别让脏数据把流打断
        return Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=min(cached_tokens, prompt_tokens),
        )

    def merge_stream_usage(self, accumulated: Usage | None, chunk: Usage) -> Usage:
        """把一帧用量并进累计值；默认「后到的整帧覆盖」，Anthropic 分两帧时由子类覆盖拼装。"""
        return chunk

    def complete_stream(
        self, req: LLMRequest, *, on_usage: UsageCallback | None = None
    ) -> Iterator[str]:
        """流式模板方法：发 SSE 请求，逐块 yield 文本增量；异常映射必须在生成器内部。"""
        url, headers, body = self.build_request(req)
        # `include_usage` 是向 OpenAI/vLLM 要 usage 的开关（DeepSeek 不传也给），拿到了才回传。
        stream_body = {**body, "stream": True, "stream_options": {"include_usage": True}}
        last_usage: Usage | None = None
        retried = False

        try:
            # 循环只为一件事：上游不认 `thinking` 时摘掉它重来一次。
            while True:
                try:
                    with httpx.Client(timeout=self._http_timeout()) as client:
                        with client.stream("POST", url, headers=headers, json=stream_body) as resp:
                            resp.raise_for_status()
                            for line in resp.iter_lines():
                                if not line:
                                    continue
                                if not line.startswith("data:"):
                                    continue
                                data_text = line[len("data:") :].strip()
                                if data_text == "[DONE]":
                                    break
                                try:
                                    data = json.loads(data_text)
                                except json.JSONDecodeError as exc:
                                    raise ProviderError(
                                        "上游流式数据不是合法 JSON", detail=data_text[:200]
                                    ) from exc
                                if not isinstance(data, dict):
                                    raise ProviderError("上游流式数据必须是 JSON 对象")
                                _check_stream_error(data)
                                usage = self.parse_stream_usage(data, req)
                                if usage is not None:
                                    last_usage = self.merge_stream_usage(last_usage, usage)
                                # 先转发思考：推理模型在正文之前可能静默数秒。
                                reasoning = self.parse_stream_reasoning(data, req)
                                if reasoning:
                                    yield StreamPiece(reasoning=reasoning)
                                text = self.parse_stream_chunk(data, req)
                                if text:
                                    yield StreamPiece(text=text)
                    break
                except httpx.HTTPStatusError as exc:
                    stripped = (
                        None
                        if retried
                        else self._retry_body_without_thinking(
                            exc.response.status_code, stream_body
                        )
                    )
                    if stripped is None:
                        raise
                    stream_body = {
                        **stripped,
                        "stream": True,
                        "stream_options": {"include_usage": True},
                    }
                    retried = True
        # 与 complete 相同的异常映射顺序：TimeoutException 是 RequestError 的子类
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("上游流式请求超时", detail=str(exc)) from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 429:
                raise RateLimitError("上游限流", detail=str(exc)) from exc
            if status >= 500:
                raise ProviderServerError(f"上游返回 {status}", detail=str(exc)) from exc
            _raise_if_context_overflow(status, exc.response, url)
            raise ProviderError(f"上游返回 {status}", detail=str(exc)) from exc
        except httpx.RequestError as exc:
            raise ProviderConnectionError("上游流式连接失败", detail=str(exc)) from exc

        # 只有流正常走完才回传：中途报错或客户端断开时没有可靠 usage。
        if last_usage is not None and on_usage is not None:
            on_usage(
                StreamUsage(
                    usage=last_usage,
                    model=req.model,
                    provider=self.name,
                    cost_usd=try_estimate_cost(req.model, last_usage)[0],
                )
            )

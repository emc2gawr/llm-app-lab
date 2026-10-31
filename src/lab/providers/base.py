"""W1-D5：Provider 抽象层（照 LiteLLM `BaseConfig` 的两个契约）。

核心思想（见 PATTERNS.md 第 1 节）：
- `build_request` 是纯函数：统一请求 → (url, headers, body)，不发网络
- `parse_response` 只做翻译：厂商 JSON → 统一 `LLMResponse`
- `complete` 是模板方法：固定「发请求 + 计时 + 异常映射 + 算成本」流程
- `complete_stream` 是流式模板方法：SSE 逐行解析成文本增量，异常映射与 complete 一致
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx

from lab.core.config import Settings, get_settings
from lab.core.cost import Usage, estimate_cost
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

    messages: list[dict[str, str]]
    model: str
    temperature: float = 0.7
    max_tokens: int | None = None
    stream: bool = False
    # OpenAI 兼容的 structured output 开关，例如 {"type": "json_object"}。
    # 放在统一请求里而不是 API 层，保证所有 provider 都能复用同一套模板方法。
    response_format: dict[str, Any] | None = None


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


class BaseProvider(ABC):
    """所有 provider 的基类。子类只需实现两个翻译方法。"""

    name: str = "base"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def _http_timeout(self) -> httpx.Timeout:
        """W3-D1：连接超时和读超时分开。

        - connect：TCP/TLS 握手，通常 5 秒内能完成；
        - read：等上游返回数据，长上下文/慢模型需要更久；
        - write/pool 用同一个读超时兜底，避免 httpx 默认的 5 秒误伤。
        """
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
        """把一条 SSE data 翻译成文本增量；默认按 OpenAI 兼容格式解析。

        厂商协议不同时（例如 Anthropic 的 event 类型），子类覆盖这个方法即可，
        不用重写整个流式模板方法。
        """
        choices = data.get("choices") or []
        if not choices:
            return None
        delta = choices[0].get("delta") or {}
        content = delta.get("content")
        return content if isinstance(content, str) else None

    def complete(self, req: LLMRequest) -> LLMResponse:
        """模板方法：子类只填翻译，发请求/计时/异常/成本都在这里统一处理。"""
        url, headers, body = self.build_request(req)
        started = time.perf_counter()

        try:
            with httpx.Client(timeout=self._http_timeout()) as client:
                resp = client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                data = resp.json()
        # 注意顺序：TimeoutException 是 RequestError 的子类，必须先捕获
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("上游请求超时", detail=str(exc)) from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 429:
                raise RateLimitError("上游限流", detail=str(exc)) from exc
            if status >= 500:
                raise ProviderServerError(f"上游返回 {status}", detail=str(exc)) from exc
            raise ProviderError(f"上游返回 {status}", detail=str(exc)) from exc
        except httpx.RequestError as exc:
            raise ProviderConnectionError("上游连接失败", detail=str(exc)) from exc

        response = self.parse_response(data, req)
        response.latency_ms = int((time.perf_counter() - started) * 1000)
        response.cost_usd = estimate_cost(req.model, response.usage)
        return response

    def complete_stream(self, req: LLMRequest) -> Iterator[str]:
        """流式模板方法：发 SSE 请求，逐块 yield 文本增量。

        SSE 协议长这样（每行一个字段，空行分隔事件）：
            data: {"choices":[{"delta":{"content":"你"}}]}
            data: [DONE]

        说明：异常映射必须放在生成器内部——因为函数体在第一次 next() 时才执行，
        调用 `complete_stream()` 本身不会发请求。
        """
        url, headers, body = self.build_request(req)
        stream_body = {**body, "stream": True}

        try:
            with httpx.Client(timeout=self._http_timeout()) as client:
                with client.stream("POST", url, headers=headers, json=stream_body) as resp:
                    resp.raise_for_status()
                    for line in resp.iter_lines():
                        if not line:
                            continue  # 空行只是事件分隔符
                        if not line.startswith("data:"):
                            continue  # 忽略 event: / id: / 注释行
                        data_text = line[len("data:") :].strip()
                        if data_text == "[DONE]":
                            break
                        try:
                            data = json.loads(data_text)
                        except json.JSONDecodeError as exc:
                            raise ProviderError(
                                "上游流式数据不是合法 JSON", detail=data_text[:200]
                            ) from exc
                        text = self.parse_stream_chunk(data, req)
                        if text:
                            yield text
        # 与 complete 相同的异常映射顺序：TimeoutException 是 RequestError 的子类
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("上游流式请求超时", detail=str(exc)) from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 429:
                raise RateLimitError("上游限流", detail=str(exc)) from exc
            if status >= 500:
                raise ProviderServerError(f"上游返回 {status}", detail=str(exc)) from exc
            raise ProviderError(f"上游返回 {status}", detail=str(exc)) from exc
        except httpx.RequestError as exc:
            raise ProviderConnectionError("上游流式连接失败", detail=str(exc)) from exc

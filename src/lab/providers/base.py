"""W1-D5：Provider 抽象层（照 LiteLLM `BaseConfig` 的两个契约）。

核心思想（见 PATTERNS.md 第 1 节）：
- `build_request` 是纯函数：统一请求 → (url, headers, body)，不发网络
- `parse_response` 只做翻译：厂商 JSON → 统一 `LLMResponse`
- `complete` 是模板方法：固定「发请求 + 计时 + 异常映射 + 算成本」流程
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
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

    @abstractmethod
    def build_request(self, req: LLMRequest) -> tuple[str, dict[str, str], dict[str, Any]]:
        """把统一请求翻译成 (url, headers, body)。必须是纯函数，不发请求。"""

    @abstractmethod
    def parse_response(self, data: dict[str, Any], req: LLMRequest) -> LLMResponse:
        """把厂商 JSON 响应翻译成统一 LLMResponse。"""

    def complete(self, req: LLMRequest) -> LLMResponse:
        """模板方法：子类只填翻译，发请求/计时/异常/成本都在这里统一处理。"""
        url, headers, body = self.build_request(req)
        started = time.perf_counter()

        try:
            with httpx.Client(timeout=self.settings.timeout_s) as client:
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

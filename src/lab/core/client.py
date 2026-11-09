"""W1-D5：LLMClient —— 唯一调用入口（SDK 核心）。

从这里开始，新代码与你原来的 `hello.py` 开始汇合：
- `hello.py::chat(prompt)` ≈ `LLMClient.complete(prompt)` 的单 provider 版本
- `LLMClient` 额外组合了：模型路由 → provider → retry → fallback → 成本累计

依赖方向（PATTERNS.md 第 5 节）：CLI / FastAPI `→ LLMClient → provider`，核心不 import 传输层。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from lab.core.config import Settings, get_settings
from lab.core.cost import format_cost
from lab.core.resilience import CircuitBreaker, ConcurrencyLimiter
from lab.core.retry import RetryPolicy
from lab.core.router import CooldownRegistry, Deployment, FallbackChain
from lab.providers.base import LLMRequest, LLMResponse, UsageCallback
from lab.providers.deepseek import DeepSeekProvider


class LLMClient:
    """把 provider / retry / fallback / 成本串成一个对上层友好的入口。"""

    def __init__(
        self,
        deployments: list[Deployment],
        *,
        settings: Settings | None = None,
        policy: RetryPolicy | None = None,
        cooldown: CircuitBreaker | None = None,
        limiter: ConcurrencyLimiter | None = None,
    ) -> None:
        if not deployments:
            raise ValueError("deployments 不能为空")
        self.settings = settings or get_settings()
        self.deployments = deployments
        self.policy = policy or RetryPolicy()
        self.cooldown: CircuitBreaker = cooldown or CooldownRegistry()
        self.limiter = limiter or ConcurrencyLimiter(
            self.settings.max_concurrency,
            acquire_timeout=self.settings.queue_timeout_s,
        )
        self.chain = FallbackChain(deployments, self.policy, self.cooldown, self.limiter)
        self.total_cost_usd = 0.0
        self.call_count = 0

    @classmethod
    def from_env(cls) -> LLMClient:
        """按 .env 构造默认客户端：默认 provider=deepseek，模型自动补前缀。"""
        settings = get_settings()
        raw_model = settings.llm_model
        model = raw_model if "/" in raw_model else f"deepseek/{raw_model}"
        return cls([Deployment(DeepSeekProvider(settings), model)], settings=settings)

    @property
    def default_model(self) -> str:
        return self.deployments[0].model

    def complete(
        self,
        prompt: str | list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        """调一次模型：字符串会自动包装成 user message。

        `response_format` 透传给 provider；例如 `{"type": "json_object"}` 会启用
        OpenAI 兼容的 JSON mode。是否真正遵守格式仍靠上层再做 Pydantic 校验。
        """
        messages = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt
        request = LLMRequest(
            messages=messages,
            model=self.default_model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
        )
        response = self.chain.complete(request)
        self.total_cost_usd += response.cost_usd
        self.call_count += 1
        return response

    def stream(
        self,
        prompt: str | list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        on_usage: UsageCallback | None = None,
    ) -> Iterator[str]:
        """流式调一次模型：逐块 yield 文本增量。

        用量通过 `on_usage` 单独回传（不是从文本里猜）：上游在最后一帧给 usage，
        `BaseProvider.parse_stream_usage` 取出来后在这里透传。传了回调但整条流
        没有 usage（例如客户端中途断开）时，回调不会被调用。
        """
        messages = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt
        request = LLMRequest(
            messages=messages,
            model=self.default_model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
        )
        yield from self.chain.complete_stream(request, on_usage=on_usage)

    def summary(self) -> str:
        """CLI 退出时打印：调用次数 + 累计成本。"""
        return f"calls={self.call_count} total_cost={format_cost(self.total_cost_usd)}"

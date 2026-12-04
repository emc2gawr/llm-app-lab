"""故障切换：按顺序尝试 deployment（主挂切备用），配合熔断/冷却与可选并发闸门。"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace

from lab.core.errors import ContextWindowExceeded, ProviderError
from lab.core.resilience import CircuitBreaker, ConcurrencyLimiter
from lab.core.retry import RetryPolicy, call_with_retry
from lab.providers.base import (
    BaseProvider,
    LLMRequest,
    LLMResponse,
    UsageCallback,
)


@dataclass
class Deployment:
    provider: BaseProvider
    model: str

    @property
    def key(self) -> str:
        return f"{self.provider.name}:{self.model}"


class CooldownRegistry(CircuitBreaker):
    """旧名兼容：fail_threshold → failure_threshold，cooldown_s → recovery_timeout。"""

    def __init__(self, fail_threshold: int = 3, cooldown_s: float = 60.0) -> None:
        super().__init__(failure_threshold=fail_threshold, recovery_timeout=cooldown_s)


@dataclass
class FallbackChain:
    deployments: list[Deployment]
    policy: RetryPolicy = field(default_factory=RetryPolicy)
    cooldown: CircuitBreaker = field(default_factory=CooldownRegistry)
    # 并发闸门放在 Chain 而不是 provider：一次请求可能顺序试多个 deployment，只应占一个名额。
    limiter: ConcurrencyLimiter | None = None

    def _ordered(self, requested: str) -> list[Deployment]:
        """把点名要的模型排到第一位，其余保持原顺序。

        这是偏好不是硬约束：裸模型名（OpenAI 风格）匹配不上时退回默认部署；
        具名 `provider/model` 匹配不上则由 `LLMClient._resolve_requested` 提前报错。
        """
        matched = [dep for dep in self.deployments if dep.model == requested]
        if not matched:
            return self.deployments
        rest = [dep for dep in self.deployments if dep.model != requested]
        return matched + rest

    def complete(self, req: LLMRequest) -> LLMResponse:
        """非流式入口：名额在整个 fallback 尝试期间只占一次。"""
        if self.limiter is None:
            return self._complete(req)
        with self.limiter.slot():
            return self._complete(req)

    def _complete(self, req: LLMRequest) -> LLMResponse:
        errors: list[str] = []
        for deployment in self._ordered(req.model):
            with self.cooldown.attempt(deployment.key) as available:
                if not available:
                    errors.append(f"{deployment.key}: 冷却中")
                    continue

                def call(dep: Deployment = deployment) -> LLMResponse:
                    return dep.provider.complete(replace(req, model=dep.model))

                try:
                    response, _ = call_with_retry(call, self.policy)
                except ContextWindowExceeded:
                    raise
                except ProviderError as exc:
                    self.cooldown.record_failure(deployment.key)
                    errors.append(f"{deployment.key}: {exc}")
                    continue

                self.cooldown.record_success(deployment.key)
                return response

        raise ProviderError("所有 provider 均不可用", detail="; ".join(errors) or "没有可用部署")

    def complete_stream(
        self, req: LLMRequest, *, on_usage: UsageCallback | None = None
    ) -> Iterator[str]:
        """流式入口：名额占用到生成器结束/被 close（提前断开时 finally 释放，避免泄漏）。"""
        if self.limiter is None:
            yield from self._complete_stream(req, on_usage=on_usage)
            return
        with self.limiter.slot():
            yield from self._complete_stream(req, on_usage=on_usage)

    def _complete_stream(
        self, req: LLMRequest, *, on_usage: UsageCallback | None = None
    ) -> Iterator[str]:
        """流式 fallback：只能在「第一个 chunk 之前」换 provider。

        先 next() 取出首块（这一步才真正建连并暴露错误）；已向客户端吐过字节后不能悄悄重来。
        """
        errors: list[str] = []
        for deployment in self._ordered(req.model):
            with self.cooldown.attempt(deployment.key) as available:
                if not available:
                    errors.append(f"{deployment.key}: 冷却中")
                    continue

                emitted = False
                try:
                    stream = deployment.provider.complete_stream(
                        replace(req, model=deployment.model), on_usage=on_usage
                    )
                    try:
                        for piece in stream:
                            emitted = True
                            yield piece
                    finally:
                        close = getattr(stream, "close", None)
                        if callable(close):
                            close()
                except ContextWindowExceeded:
                    raise
                except ProviderError as exc:
                    self.cooldown.record_failure(deployment.key)
                    if emitted:
                        raise
                    errors.append(f"{deployment.key}: {exc}")
                    continue

                self.cooldown.record_success(deployment.key)
                return

        raise ProviderError("所有 provider 均不可用", detail="; ".join(errors) or "没有可用部署")

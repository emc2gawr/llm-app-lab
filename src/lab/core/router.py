"""W1-D5：故障切换（fallback + cooldown）。

对应 LiteLLM 的 `Router` 简化版：
- `Deployment`：一个可用的 provider + 模型组合
- `CooldownRegistry`：失败 N 次后冷却 M 秒，冷却期内直接跳过
- `FallbackChain`：按顺序尝试 deployment，主挂切备用
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace

from lab.core.errors import ProviderError
from lab.core.retry import RetryPolicy, call_with_retry
from lab.providers.base import BaseProvider, LLMRequest, LLMResponse


@dataclass
class Deployment:
    provider: BaseProvider
    model: str

    @property
    def key(self) -> str:
        return f"{self.provider.name}:{self.model}"


@dataclass
class CooldownRegistry:
    """记录每个 deployment 的连续失败次数，达到阈值后冷却一段时间。"""

    fail_threshold: int = 3
    cooldown_s: float = 60.0
    _failures: dict[str, int] = field(default_factory=dict)
    _blocked_until: dict[str, float] = field(default_factory=dict)

    def record_failure(self, key: str, *, now: float | None = None) -> None:
        current = time.monotonic() if now is None else now
        failures = self._failures.get(key, 0) + 1
        self._failures[key] = failures
        if failures >= self.fail_threshold:
            self._blocked_until[key] = current + self.cooldown_s
            self._failures[key] = 0

    def record_success(self, key: str) -> None:
        self._failures.pop(key, None)
        self._blocked_until.pop(key, None)

    def is_available(self, key: str, *, now: float | None = None) -> bool:
        blocked_until = self._blocked_until.get(key)
        if blocked_until is None:
            return True
        current = time.monotonic() if now is None else now
        return current >= blocked_until


@dataclass
class FallbackChain:
    deployments: list[Deployment]
    policy: RetryPolicy = field(default_factory=RetryPolicy)
    cooldown: CooldownRegistry = field(default_factory=CooldownRegistry)

    def complete(self, req: LLMRequest) -> LLMResponse:
        errors: list[str] = []
        for deployment in self.deployments:
            if not self.cooldown.is_available(deployment.key):
                errors.append(f"{deployment.key}: 冷却中")
                continue

            def call(dep: Deployment = deployment) -> LLMResponse:
                return dep.provider.complete(replace(req, model=dep.model))

            try:
                response, _ = call_with_retry(call, self.policy)
            except ProviderError as exc:
                self.cooldown.record_failure(deployment.key)
                errors.append(f"{deployment.key}: {exc}")
                continue

            self.cooldown.record_success(deployment.key)
            return response

        raise ProviderError("所有 provider 均不可用", detail="; ".join(errors) or "没有可用部署")

    def complete_stream(self, req: LLMRequest) -> Iterator[str]:
        """流式 fallback：只能在「第一个 chunk 之前」换 provider。

        原因：一旦已经向客户端吐出字节，就不能悄悄换 provider 重来，
        否则客户端会收到重复/拼接错乱的内容。所以先把生成器的第一个 chunk
        取出来（这一步会真正建立连接并暴露错误），成功后才开始 yield。
        """
        errors: list[str] = []
        for deployment in self.deployments:
            if not self.cooldown.is_available(deployment.key):
                errors.append(f"{deployment.key}: 冷却中")
                continue

            stream = deployment.provider.complete_stream(replace(req, model=deployment.model))
            try:
                first = next(stream)  # 触发连接；失败会在这里抛错
            except StopIteration:
                self.cooldown.record_success(deployment.key)
                return
            except ProviderError as exc:
                self.cooldown.record_failure(deployment.key)
                errors.append(f"{deployment.key}: {exc}")
                continue

            self.cooldown.record_success(deployment.key)
            yield first
            yield from stream
            return

        raise ProviderError("所有 provider 均不可用", detail="; ".join(errors) or "没有可用部署")

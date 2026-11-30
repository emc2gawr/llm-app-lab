"""W3-D1：故障切换（fallback + 熔断/冷却）。

对应 LiteLLM 的 `Router` 简化版：
- `Deployment`：一个可用的 provider + 模型组合
- `CircuitBreaker`：连续失败 N 次后短路 M 秒，冷却结束后只放一个探针
- `FallbackChain`：按顺序尝试 deployment，主挂切备用

W3-D1 改动：把 W1 的 `CooldownRegistry` 升级为 `core/resilience.py` 里的
`CircuitBreaker`；旧名字保留成薄薄的兼容子类，外部代码和测试不用改。
"""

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
    """W1 兼容名：参数映射到新熔断器。

    - fail_threshold -> failure_threshold
    - cooldown_s     -> recovery_timeout

    之所以保留这个类，是因为 W1/W2 的测试和调用方都用了旧名字；
    内部行为已经统一由 `CircuitBreaker` 实现，避免维护两份状态机。
    """

    def __init__(self, fail_threshold: int = 3, cooldown_s: float = 60.0) -> None:
        super().__init__(failure_threshold=fail_threshold, recovery_timeout=cooldown_s)


@dataclass
class FallbackChain:
    deployments: list[Deployment]
    policy: RetryPolicy = field(default_factory=RetryPolicy)
    cooldown: CircuitBreaker = field(default_factory=CooldownRegistry)
    # W3-D1：可选并发闸门。放在 Chain 而不是 provider 里，是因为一次请求
    # 可能顺序尝试多个 deployment，应该只占一个「用户请求」名额。
    limiter: ConcurrencyLimiter | None = None

    def _ordered(self, requested: str) -> list[Deployment]:
        """把「客户端点名要的模型」排到第一位，其余保持原顺序。

        为什么不是「命中就只试它」：那样一挂就整条请求失败，把 W3 做好的降级白丢了。
        为什么不是「没命中就报错」：`/v1/chat/completions` 的 `model` 允许传
        OpenAI 风格的裸模型名（`gpt-4o-mini`），那种字符串可能永远匹配不上
        `provider/model` 形式的 deployment 名；这时退回「用默认部署」才是兼容行为。
        所以这里的语义是**偏好**，不是硬约束。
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
            if not self.cooldown.is_available(deployment.key):
                errors.append(f"{deployment.key}: 冷却中")
                continue

            def call(dep: Deployment = deployment) -> LLMResponse:
                return dep.provider.complete(replace(req, model=dep.model))

            try:
                response, _ = call_with_retry(call, self.policy)
            except ContextWindowExceeded:
                # **不降级、不记冷却**。换一家 provider 也没用：超窗说的是
                # 「这次请求的输入太长」，不是「这家上游有病」。同一个历史发给
                # 任何模型都会被拒，而去别的 provider 试一遍要花一次往返和
                # 一次真金白银的调用。
                #
                # 更要紧的是语义：上层（`lab.agent.loop`）拿这个异常当信号去
                # 压缩历史。在这里被降级成「所有 provider 均不可用」的话，
                # 那套压缩逻辑一次都不会触发 —— 用户看到的是「上游挂了」，
                # 实际该做的是把历史压短。这条是单测抓出来的（见
                # `tests/unit/test_agent_compaction_loop.py`）。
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
        """流式入口：名额一直占用到生成器结束/被 close。

        如果调用方提前断开，`closing` 会触发 finally，释放名额；
        否则客户端一断，线程池名额就泄漏了。
        """
        if self.limiter is None:
            yield from self._complete_stream(req, on_usage=on_usage)
            return
        with self.limiter.slot():
            yield from self._complete_stream(req, on_usage=on_usage)

    def _complete_stream(
        self, req: LLMRequest, *, on_usage: UsageCallback | None = None
    ) -> Iterator[str]:
        """流式 fallback：只能在「第一个 chunk 之前」换 provider。

        原因：一旦已经向客户端吐出字节，就不能悄悄换 provider 重来，
        否则客户端会收到重复/拼接错乱的内容。所以先把生成器的第一个 chunk
        取出来（这一步会真正建立连接并暴露错误），成功后才开始 yield。
        """
        errors: list[str] = []
        for deployment in self._ordered(req.model):
            if not self.cooldown.is_available(deployment.key):
                errors.append(f"{deployment.key}: 冷却中")
                continue

            stream = deployment.provider.complete_stream(
                replace(req, model=deployment.model), on_usage=on_usage
            )
            try:
                first = next(stream)  # 触发连接；失败会在这里抛错
            except StopIteration:
                self.cooldown.record_success(deployment.key)
                return
            except ContextWindowExceeded:
                # 同 `_complete`：超窗不是「这家上游有病」，换一家也一样，
                # 而且要留给上层去压缩历史。所以不记冷却、直接上抛。
                raise
            except ProviderError as exc:
                self.cooldown.record_failure(deployment.key)
                errors.append(f"{deployment.key}: {exc}")
                continue

            self.cooldown.record_success(deployment.key)
            yield first
            yield from stream
            return

        raise ProviderError("所有 provider 均不可用", detail="; ".join(errors) or "没有可用部署")

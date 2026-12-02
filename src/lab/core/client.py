"""LLMClient：模型调用统一入口（路由 → provider → retry → fallback → 成本累计）。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from typing import Any

from lab import balance as balance_store
from lab.core import request_scope
from lab.core.budget import ensure_fits
from lab.core.config import Settings, get_settings
from lab.core.cost import format_cost
from lab.core.errors import NoModelConfiguredError, UnknownModelError
from lab.core.resilience import CircuitBreaker, ConcurrencyLimiter
from lab.core.retry import RetryPolicy
from lab.core.router import CooldownRegistry, Deployment, FallbackChain
from lab.providers import balance as balance_probe
from lab.providers.base import LLMRequest, LLMResponse, UsageCallback
from lab.providers.registry import build_provider
from lab.providers.store import ProviderConfig
from lab.providers.store import load_all as load_custom_providers

logger = logging.getLogger(__name__)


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
        balances: dict[str, ProviderConfig] | None = None,
    ) -> None:
        # 空部署是合法状态：没配模型时客户端也要能构造，真正调用时由 default_model
        # 抛 NoModelConfiguredError（→409）。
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
        # 只有配了余额查询的 provider 才进这张表；没配时请求路径上零额外开销。
        self.balances: dict[str, ProviderConfig] = dict(balances or {})

    @classmethod
    def from_providers(cls) -> LLMClient:
        """按 `data/providers.json` 里的 provider 构造客户端；顺序即 fallback 顺序，首个模型是默认模型。

        一个模型都没有时返回空部署客户端而不是抛异常（真正调用时才抛 `NoModelConfiguredError` →409）。
        """
        settings = get_settings()
        deployments: list[Deployment] = []
        balances: dict[str, ProviderConfig] = {}
        for config in load_custom_providers():
            provider = build_provider(config, settings)
            deployments.extend(
                Deployment(provider, f"{config.id}/{name}") for name in config.models
            )
            if config.balance is not None:
                balances[config.id] = config
        return cls(deployments, settings=settings, balances=balances)

    @property
    def has_model(self) -> bool:
        """有没有可用的模型；不抛异常，给启动横幅 / 体检 / 前端空态用。"""
        return bool(self.deployments)

    @property
    def default_model(self) -> str:
        """默认模型 = 第一个 provider 的第一个模型；没有模型时抛 `NoModelConfiguredError`（→409，不是 500）。"""
        if not self.deployments:
            raise NoModelConfiguredError(
                "还没有配置任何模型",
                detail=(
                    "打开 Web 界面 → 设置 → 模型提供商 → 添加一个 API；"
                    "或直接编辑 data/providers.json"
                ),
            )
        return self.deployments[0].model

    def _resolve_requested(self, model: str | None) -> str:
        """决定本次请求用哪个模型名。

        带 `/` 的具名 `provider/model` 匹配不上必须报错，不能静默退回默认部署（等于把请求
        转给另一个厂商，成本也记错）；裸模型名匹配不上则退回默认部署（兼容 OpenAI 风格，
        偏好不是硬约束）。
        """
        # 先取默认模型：没配时在这里抛 409，而不是让 _ordered() 索引空列表变成 500。
        default = self.default_model
        if not model:
            return default
        if "/" in model and not any(dep.model == model for dep in self.deployments):
            available = ", ".join(dep.model for dep in self.deployments) or "(无)"
            raise UnknownModelError(
                f"模型不可用: {model}",
                detail=f"可用: {available}",
            )
        return model

    def complete(
        self,
        prompt: str | list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
        model: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        thinking: bool | None = None,
    ) -> LLMResponse:
        """调一次模型；字符串 prompt 会包装成 user message。

        `response_format` / `tools` 只透传给 provider，不执行工具、不校验格式；`model` 不传则用默认模型。
        """
        messages = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt
        request = LLMRequest(
            messages=messages,
            model=self._resolve_requested(model),
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            tools=tools,
            thinking=thinking,
        )
        ensure_fits(
            messages=request.messages,
            max_tokens=max_tokens,
            context_tokens=self.settings.model_context_tokens,
        )
        ensure_fits(
            messages=request.messages,
            max_tokens=max_tokens,
            context_tokens=self.settings.model_context_tokens,
        )
        ensure_fits(
            messages=request.messages,
            max_tokens=max_tokens,
            context_tokens=self.settings.model_context_tokens,
        )
        provider_id = self._provider_of(request.model)
        before = self._balance_before(provider_id)
        served_by: str | None = None
        try:
            response = self.chain.complete(request)
            served_by = response.provider
        finally:
            if before is not None:
                # 失败也记：429/超时之后上游可能已经计过费。
                self._balance_after(before, served_by=served_by)
        self.total_cost_usd += response.cost_usd
        self.call_count += 1
        return response

    def stream(
        self,
        prompt: str | list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        on_usage: UsageCallback | None = None,
        model: str | None = None,
        thinking: bool | None = None,
    ) -> Iterator[str]:
        """流式调一次模型，逐块 yield 文本增量。

        用量由 `on_usage` 从最后一帧的 usage 回传；客户端中途断开、整条流没有 usage 时不会被调用。
        """
        messages = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt
        request = LLMRequest(
            messages=messages,
            model=self._resolve_requested(model),
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            thinking=thinking,
        )
        ensure_fits(
            messages=request.messages,
            max_tokens=max_tokens,
            context_tokens=self.settings.model_context_tokens,
        )
        ensure_fits(
            messages=request.messages,
            max_tokens=max_tokens,
            context_tokens=self.settings.model_context_tokens,
        )
        ensure_fits(
            messages=request.messages,
            max_tokens=max_tokens,
            context_tokens=self.settings.model_context_tokens,
        )
        provider_id = self._provider_of(request.model)
        before = self._balance_before(provider_id)
        try:
            yield from self.chain.complete_stream(request, on_usage=on_usage)
        finally:
            # 客户端中途断开也会走到这里；流式拿不到真实 provider，fallback 时会记到请求的
            # provider 账上（已知近似，非流式那条路径会用真实 provider 校验）。
            if before is not None:
                self._balance_after(before, served_by=None)

    @staticmethod
    def _provider_of(model_name: str) -> str:
        """`acme/gpt-4o-mini` -> `acme`；没有 `/` 的名字原样返回。"""
        return model_name.split("/", 1)[0]

    def _balance_before(self, provider_id: str) -> balance_probe.BalanceReading | None:
        """请求前读一次余额；没配查询或读取失败返回 None（整条路径短路）。"""
        config = self.balances.get(provider_id)
        if config is None:
            return None
        reading = balance_probe.cached(config)
        if reading is not None:
            balance_store.record_safely(
                provider_id,
                unit=reading.unit,
                kind="before",
                amount=reading.amount,
                request_id=request_scope.current(),
            )
        return reading

    def _balance_after(
        self,
        before: balance_probe.BalanceReading,
        *,
        served_by: str | None,
    ) -> None:
        """请求后在后台线程再读一次并落库。

        外部 HTTP（8 秒超时）不能放进响应路径；线程是 daemon，丢掉的采样点由窗口首尾差补上。
        """
        config = self.balances.get(before.provider_id)
        if config is None:
            return
        # fallback 换到了别家：这一对 before/after 量的是另一台服务器上的钱，
        # 记下来只会让「单次花费」忽大忽小。
        if served_by is not None and served_by != before.provider_id:
            return
        request_id = request_scope.current()

        def work() -> None:
            reading = balance_probe.probe(config)
            if reading is None:
                return
            balance_store.record_safely(
                before.provider_id,
                unit=reading.unit,
                kind="after",
                amount=reading.amount,
                request_id=request_id,
            )

        threading.Thread(target=work, name="balance-probe", daemon=True).start()

    def summary(self) -> str:
        """CLI 退出时打印：调用次数 + 累计成本。"""
        return f"calls={self.call_count} total_cost={format_cost(self.total_cost_usd)}"

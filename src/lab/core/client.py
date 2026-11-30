"""W1-D5：LLMClient —— 唯一调用入口（SDK 核心）。

从这里开始，新代码与你原来的 `hello.py` 开始汇合：
- `hello.py::chat(prompt)` ≈ `LLMClient.complete(prompt)` 的单 provider 版本
- `LLMClient` 额外组合了：模型路由 → provider → retry → fallback → 成本累计

依赖方向（PATTERNS.md 第 5 节）：CLI / FastAPI `→ LLMClient → provider`，核心不 import 传输层。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from typing import Any

from lab import balance as balance_store
from lab.core import request_scope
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
        # 空部署是**合法状态**（W12）：没配模型时客户端仍要能构造出来，
        # 好让 `/v1/models`、设置页、体检这些不需要模型的接口继续工作。
        # 真正要调模型时由 `default_model` 抛 `NoModelConfiguredError`（→409）。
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
        # 只有配了余额查询的 provider 才进这张表（W13）：没配的用户在请求
        # 路径上零额外开销 —— 不是「查一次算一次」，而是连字典都不查。
        self.balances: dict[str, ProviderConfig] = dict(balances or {})

    @classmethod
    def from_providers(cls) -> LLMClient:
        """按设置页里保存的 provider 构造客户端（`data/providers.json`）。

        **模型只来自这一个文件**（W12 起 `.env` 里不再有 `LLM_*`）：加一家第三方
        中转站不用改文件、不用重启进程 —— 设置页保存时路由会
        `get_client.cache_clear()`，下一次请求就重新构造。

        顺序 = 文件里的顺序 = 用户在设置页添加的顺序，**第一个模型就是默认模型**。
        不做「设为默认」标记：多存一个字段就多一种悬空状态（标记的模型被删了），
        而文件顺序天然有效 —— 删掉第一个，第二个自动顶上。

        一个模型都没有时返回**空部署**的客户端而不是抛异常：设置页要能打开、
        `/v1/models` 要能返回空列表好让前端引导用户去添加。真正调模型时才会撞上
        `NoModelConfiguredError`（→409）。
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
        """有没有可用的模型。给启动横幅 / 体检 / 前端空态用 —— 它不抛异常。"""
        return bool(self.deployments)

    @property
    def default_model(self) -> str:
        """默认模型 = 配置里第一个 provider 的第一个模型。

        没有模型时抛 `NoModelConfiguredError`（→409）：这是**还没配置**，
        不是服务坏了。前端拿到 409 应该直接引导「去设置页添加模型提供商」，
        而不是显示一句「服务器错误」。
        """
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
        """决定这次请求用哪个模型名，并拦下「点名了不存在的 provider」。

        分层的理由（这是本方法存在的全部原因）：

        - **带 `/`**：`acme/gpt-4o-mini` 是具名前缀，说的是「我要走 acme 这个
          provider」，不是「我偏好某个模型」。匹配不上任何 deployment 时必须报错 ——
          退回默认部署等于把请求静默转给另一个厂商，用户以为在跟自己的网关对话，
          实际拿到默认厂商的回复，成本还记在默认 key 上。这种「看起来成功」的
          失败比 500 难查得多。
        - **裸名**：`gpt-4o-mini` 是 OpenAI 风格的模型名，没有 provider 语义。
          它永远匹配不上 `provider/model` 形式的 deployment 名，退回默认部署
          是兼容行为（`_ordered()` docstring 里的「偏好不是硬约束」保留在这条上）。

        典型触发场景：前端 localStorage 里存着已被删除的 `provider/model`。
        """
        # 先取一次默认模型：没配模型时就在这一行抛 409，
        # 而不是等 `_ordered()` 去索引一个空列表（那是 IndexError → 500）。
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
        """调一次模型：字符串会自动包装成 user message。

        `response_format` 透传给 provider；例如 `{"type": "json_object"}` 会启用
        OpenAI 兼容的 JSON mode。是否真正遵守格式仍靠上层再做 Pydantic 校验。

        `tools` 是 W7 新增的 Function Calling 工具清单（OpenAI 的 `tools` 数组）。
        传了它上游可能返回 `tool_calls` 而不是文本，那时代理循环（`lab.agent`）
        要自己执行工具再回填；本方法只负责透传，不判断内容也不执行工具。

        `model` 是 W6.5 二期新增的**可选**目标模型（`provider/name` 全名）。
        不传 = `self.default_model`，与之前完全一致；传了就在 `FallbackChain`
        里优先尝试它（见 `router.FallbackChain._ordered`）。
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
        """流式调一次模型：逐块 yield 文本增量。

        用量通过 `on_usage` 单独回传（不是从文本里猜）：上游在最后一帧给 usage，
        `BaseProvider.parse_stream_usage` 取出来后在这里透传。传了回调但整条流
        没有 usage（例如客户端中途断开）时，回调不会被调用。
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
        provider_id = self._provider_of(request.model)
        before = self._balance_before(provider_id)
        try:
            yield from self.chain.complete_stream(request, on_usage=on_usage)
        finally:
            # 客户端中途断开也会走到这里；流式时拿不到 `response.provider`，
            # 只能按「请求的 provider」记 —— 发生 fallback 时会记到别家账上，
            # 已知近似（非流式那条路径会用真实 provider 校验）。
            if before is not None:
                self._balance_after(before, served_by=None)

    # ---------------------------------------------------------- 余额快照
    @staticmethod
    def _provider_of(model_name: str) -> str:
        """`acme/gpt-4o-mini` -> `acme`。没有 `/` 的名字（理论上到不了这里）原样返回。"""
        return model_name.split("/", 1)[0]

    def _balance_before(self, provider_id: str) -> balance_probe.BalanceReading | None:
        """请求前读一次余额；没配查询或查询失败返回 None（整条路径短路）。"""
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
        """请求后**在后台线程**再读一次并落库。

        为什么丢线程：这是一次外部 HTTP（8 秒超时），放进响应路径上就是把
        聊天的尾延迟交给另一个无关的服务。线程是 daemon，进程退出时不等它；
        丢掉的采样点会被窗口首尾差补上，不影响花钱总额。
        """
        config = self.balances.get(before.provider_id)
        if config is None:
            return
        # fallback 换到了别家：这一对 before/after 量的是另一台服务器上的钱，
        # 记下来只会让「单次花费」看起来忽大忽小。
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

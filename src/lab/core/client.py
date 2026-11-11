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
from lab.core.errors import UnknownModelError
from lab.core.resilience import CircuitBreaker, ConcurrencyLimiter
from lab.core.retry import RetryPolicy
from lab.core.router import CooldownRegistry, Deployment, FallbackChain
from lab.providers.base import LLMRequest, LLMResponse, UsageCallback
from lab.providers.custom import CustomProvider
from lab.providers.deepseek import DeepSeekProvider
from lab.providers.store import load_all as load_custom_providers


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
        """按 .env 构造默认客户端：默认 provider=deepseek，模型自动补前缀。

        设置页二期：`data/providers.json` 里的每个自定义模型都追加成一个部署，
        排在默认部署**之后**——它们是降级候选，不是默认目标。这样做的效果是
        `/v1/chat/completions` 传 `model: "acme/gpt-4o-mini"` 时，`FallbackChain`
        里已经有这个 deployment，`_ordered()` 能把它提到第一位并成功命中；
        而请求还是不带 model 时，行为与之前一字不差。
        """
        settings = get_settings()
        raw_model = settings.llm_model
        model = raw_model if "/" in raw_model else f"deepseek/{raw_model}"
        deployments = [Deployment(DeepSeekProvider(settings), model)]
        for config in load_custom_providers():
            provider = CustomProvider(config, settings)
            deployments.extend(
                Deployment(provider, f"{config.id}/{name}") for name in config.models
            )
        return cls(deployments, settings=settings)

    @property
    def default_model(self) -> str:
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
        if not model:
            return self.default_model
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
        )
        response = self.chain.complete(request)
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
        )
        yield from self.chain.complete_stream(request, on_usage=on_usage)

    def summary(self) -> str:
        """CLI 退出时打印：调用次数 + 累计成本。"""
        return f"calls={self.call_count} total_cost={format_cost(self.total_cost_usd)}"

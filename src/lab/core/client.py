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
from lab.core.errors import NoModelConfiguredError, UnknownModelError
from lab.core.resilience import CircuitBreaker, ConcurrencyLimiter
from lab.core.retry import RetryPolicy
from lab.core.router import CooldownRegistry, Deployment, FallbackChain
from lab.providers.base import LLMRequest, LLMResponse, UsageCallback
from lab.providers.registry import build_provider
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
        for config in load_custom_providers():
            provider = build_provider(config, settings)
            deployments.extend(
                Deployment(provider, f"{config.id}/{name}") for name in config.models
            )
        return cls(deployments, settings=settings)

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

"""W1-D5：成本估算。

设计（照 PATTERNS.md 第 3 节）：
- 价格是数据：`src/lab/data/pricing.json`，按 `provider/model` 全名做键
- 计算是纯函数：`estimate_cost(model, usage)`，不联网、不读环境变量
- 未知模型抛 `ConfigError`，不静默返回 0
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from lab.core.errors import ConfigError

_PRICING_PATH = Path(__file__).resolve().parents[1] / "data" / "pricing.json"


@dataclass(frozen=True)
class Usage:
    """一次调用的 token 用量。"""

    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int = 0

    def __post_init__(self) -> None:
        if self.prompt_tokens < 0 or self.completion_tokens < 0 or self.cached_tokens < 0:
            raise ValueError("token 数不能为负")
        if self.cached_tokens > self.prompt_tokens:
            raise ValueError("cached_tokens 不能超过 prompt_tokens")

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@lru_cache(maxsize=1)
def _pricing() -> dict[str, Any]:
    try:
        raw = _PRICING_PATH.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError("价格表不存在", detail=str(_PRICING_PATH)) from exc
    try:
        data: dict[str, Any] = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError("价格表不是合法 JSON", detail=str(exc)) from exc
    return data


def _candidate_keys(model: str) -> list[str]:
    """查价格时依次尝试的键：先全名，再去掉首个 `/` 前面的 provider 前缀。

    为什么要回退：provider id 是用户自己起的（`acme`、`my-relay`），而
    `src/lab/data/pricing.json` 里给的是**模型**的公开单价。只按全名查意味着
    同一张表对每个自定义 provider 都要抄一遍，且用户改个 id 价格就全丢了。
    回退规则很窄：只剥一层前缀、不做模糊匹配，全名命中永远优先（不同 provider
    对同名模型收不同价时，按全名写一条就覆盖）。
    """
    keys = [model]
    if "/" in model:
        tail = model.split("/", 1)[1]
        if tail != model:
            keys.append(tail)
    return keys


def get_price(model: str) -> dict[str, Any]:
    """按 `provider/model` 全名取价格条目，查不到再按裸模型名查；都没有就抛 ConfigError。"""
    table = _pricing()
    for key in _candidate_keys(model):
        if key in table:
            return table[key]
    raise ConfigError(
        f"未知模型: {model}",
        detail="价格表里没有这个 provider/model，也没有同名的裸模型条目（注意前缀要和 provider 一致）",
    )


def estimate_cost(model: str, usage: Usage) -> float:
    """估算一次调用的美元成本。

    价格表用「每百万 token」写，计算时除以 1_000_000。
    缓存命中的 token 从 prompt 里扣掉，按 cache 单价算。
    """
    entry = get_price(model)
    input_rate = float(entry["input_cost_per_1m_tokens"]) / 1_000_000
    output_rate = float(entry["output_cost_per_1m_tokens"]) / 1_000_000
    cache_rate = (
        float(entry.get("cache_read_cost_per_1m_tokens", entry["input_cost_per_1m_tokens"]))
        / 1_000_000
    )

    billable_prompt = usage.prompt_tokens - usage.cached_tokens
    return (
        billable_prompt * input_rate
        + usage.cached_tokens * cache_rate
        + usage.completion_tokens * output_rate
    )


def is_priced(model: str) -> bool:
    """价格表里有没有这个模型。给 UI 用：不知道价格的模型要把成本显示成「未知」，
    而不是一个看起来很确定的 $0.000000。"""
    try:
        get_price(model)
    except ConfigError:
        return False
    return True


def try_estimate_cost(model: str, usage: Usage) -> tuple[float, bool]:
    """宽松版 `estimate_cost`：价格未知时返回 `(0.0, False)` 而不是抛错。

    为什么需要两个入口：`estimate_cost` 的「未知模型必须报错」是**正确**的默认
    —— 它保护的是「价格表漏了一条，成本被静默少算」这类账目事故。但运行期新增的
    自定义 provider 天然不在价格表里（用户刚填的地址，我们无从知道单价），
    如果 provider 层还无条件调用严格版，用户第一次请求就会收到 502「未知模型」，
    而这明明是配置成功之后的一次正常调用。

    所以边界划在这里：**严格版给「我们保证有价格的模型」用（测试、CLI、账单核对），
    宽松版给「用户自己带来的模型」用（自定义 provider 的每一次请求）**。
    第二返回值就是给调用方判断要不要提示「成本未计入」的。
    """
    try:
        return estimate_cost(model, usage), True
    except ConfigError:
        return 0.0, False


def format_cost(cost_usd: float) -> str:
    """CLI 展示用：保留 6 位小数，小额成本不丢精度。"""
    return f"${cost_usd:.6f}"

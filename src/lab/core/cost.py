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


def get_price(model: str) -> dict[str, Any]:
    """按 `provider/model` 全名取价格条目；没有就抛 ConfigError。"""
    try:
        return _pricing()[model]
    except KeyError as exc:
        raise ConfigError(
            f"未知模型: {model}",
            detail="价格表里没有这个 provider/model（注意前缀要和 provider 一致）",
        ) from exc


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


def format_cost(cost_usd: float) -> str:
    """CLI 展示用：保留 6 位小数，小额成本不丢精度。"""
    return f"${cost_usd:.6f}"

"""成本估算：按 `provider/model` 查价格表（`src/lab/data/pricing.json`），未知模型抛 `ConfigError`。"""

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
    """查价键：先全名，再去掉首个 `/` 前的 provider 前缀。

    价格表收录的是公开模型单价，provider id 是用户自起的；回退只剥一层前缀、不做模糊匹配，
    全名命中永远优先。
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
    """估算一次调用的美元成本；价格表按「每百万 token」写，缓存命中的 token 按 cache 单价算。"""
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
    """价格表里有没有这个模型；UI 靠它把未知价格显示成「未知」而不是 $0.000000。"""
    try:
        get_price(model)
    except ConfigError:
        return False
    return True


def try_estimate_cost(model: str, usage: Usage) -> tuple[float, bool]:
    """宽松版 `estimate_cost`：价格未知时返回 `(0.0, False)` 而不是抛错。

    严格版用于「我们保证有价格」的模型（测试 / CLI / 账单核对），宽松版用于用户自带的自定义
    provider —— 否则第一次请求就会变成 502「未知模型」。第二返回值供调用方提示「成本未计入」。
    """
    try:
        return estimate_cost(model, usage), True
    except ConfigError:
        return 0.0, False


def format_cost(cost_usd: float) -> str:
    """CLI 展示用：保留 6 位小数，小额成本不丢精度。"""
    return f"${cost_usd:.6f}"

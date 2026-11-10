"""W1-D5：成本估算单元测试（纯函数，不联网、不花钱）。"""

from __future__ import annotations

import pytest

from lab.core.cost import (
    Usage,
    estimate_cost,
    format_cost,
    is_priced,
    try_estimate_cost,
)
from lab.core.errors import ConfigError

MODEL = "deepseek/deepseek-flash"


def test_standard_price_1000_prompt_500_completion() -> None:
    # 1000 * 0.30/1M + 500 * 1.20/1M = 0.0003 + 0.0006 = 0.0009
    assert estimate_cost(MODEL, Usage(prompt_tokens=1000, completion_tokens=500)) == pytest.approx(
        0.0009
    )


def test_cached_tokens_are_cheaper() -> None:
    # 400 * 0.30/1M + 600 * 0.006/1M + 500 * 1.20/1M
    # = 0.00012 + 0.0000036 + 0.0006 = 0.0007236
    cost = estimate_cost(MODEL, Usage(prompt_tokens=1000, completion_tokens=500, cached_tokens=600))
    assert cost == pytest.approx(0.0007236)


def test_unknown_model_raises_config_error() -> None:
    with pytest.raises(ConfigError) as exc_info:
        estimate_cost("openai/deepseek-flash", Usage(prompt_tokens=1, completion_tokens=1))
    assert "未知模型" in exc_info.value.message


def test_total_tokens() -> None:
    assert Usage(prompt_tokens=3, completion_tokens=5).total_tokens == 8


def test_cached_tokens_cannot_exceed_prompt() -> None:
    with pytest.raises(ValueError, match="cached_tokens"):
        Usage(prompt_tokens=10, completion_tokens=5, cached_tokens=11)


def test_format_cost() -> None:
    assert format_cost(0.0009) == "$0.000900"


def test_is_priced_true_for_known_model() -> None:
    assert is_priced(MODEL) is True


def test_is_priced_false_for_unknown_model() -> None:
    """自定义 provider 的模型天然不在价格表里 —— UI 要据此显示「未知」而不是 $0。"""
    assert is_priced("acme/gpt-4o-mini") is False


def test_try_estimate_cost_returns_cost_and_flag_for_known() -> None:
    cost, known = try_estimate_cost(MODEL, Usage(prompt_tokens=1000, completion_tokens=500))

    assert known is True
    assert cost == pytest.approx(0.0009)


def test_try_estimate_cost_swallows_unknown_model() -> None:
    """宽松版的全部意义：用户刚填的模型不该让第一次请求 502。"""
    cost, known = try_estimate_cost(
        "acme/gpt-4o-mini", Usage(prompt_tokens=10, completion_tokens=5)
    )

    assert known is False
    assert cost == 0.0

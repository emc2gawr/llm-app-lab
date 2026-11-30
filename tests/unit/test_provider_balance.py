"""W13：余额查询的三种预设。

立场：这层唯一的职责是「把三种账单接口的形状翻译成一个数」，所以每条用例
都钉住一个具体形状 —— 单位是分、`/v1` 要被剥掉、JSON 路径写错要静默成 None。
**不抛异常**是硬约束：它跑在请求路径上（缓存未命中时），抛一次就等于聊天 500。
"""

from __future__ import annotations

import httpx
import pytest
import respx

from lab.providers import balance as bp
from lab.providers.store import BalanceConfig, ProviderConfig


def _provider(**overrides: object) -> ProviderConfig:
    balance_kwargs: dict[str, object] = {"preset": "openai-billing"}
    balance_kwargs.update(overrides)
    # `base_url` 是 provider 的字段，不是 balance 的；用例里方便起见混着传。
    base_url = str(balance_kwargs.pop("base_url", "https://gw.example/v1"))
    config = ProviderConfig(
        id="acme",
        label="Acme",
        base_url=base_url,
        api_key="sk-acme-1",
        models=["gpt-4o-mini"],
        created_at=1,
        balance=BalanceConfig(**balance_kwargs),  # type: ignore[arg-type]
    )
    return config


def test_openai_billing_subtracts_usage_in_cents() -> None:
    """one-api 的 usage 单位是「分」：1250 分 = $12.50，不是 $1250。"""
    config = _provider(preset="openai-billing")
    with respx.mock:
        respx.get("https://gw.example/dashboard/billing/subscription").mock(
            return_value=httpx.Response(200, json={"hard_limit_usd": 100.0})
        )
        respx.get("https://gw.example/dashboard/billing/usage").mock(
            return_value=httpx.Response(200, json={"total_usage": 1250})
        )
        reading = bp.probe(config)

    assert reading is not None
    assert reading.amount == pytest.approx(87.5)
    assert reading.unit == "usd"
    assert reading.provider_id == "acme"


def test_openai_billing_strips_v1_suffix_from_base_url() -> None:
    """用户填 `https://gw.example/v1`（OpenAI 风格）时不能拼出 `/v1/dashboard/...`。"""
    config = _provider(preset="openai-billing")
    with respx.mock:
        sub = respx.get("https://gw.example/dashboard/billing/subscription").mock(
            return_value=httpx.Response(200, json={"hard_limit_usd": 10})
        )
        respx.get("https://gw.example/dashboard/billing/usage").mock(
            return_value=httpx.Response(200, json={"total_usage": 0})
        )
        bp.probe(config)

    assert sub.calls[0].request.url.path == "/dashboard/billing/subscription"


def test_openai_billing_usage_requires_a_date_range() -> None:
    """用量接口要 start_date/end_date；显式给区间比赌中转站的默认值稳。"""
    config = _provider(preset="openai-billing")
    with respx.mock:
        respx.get("https://gw.example/dashboard/billing/subscription").mock(
            return_value=httpx.Response(200, json={"hard_limit_usd": 10})
        )
        usage = respx.get("https://gw.example/dashboard/billing/usage").mock(
            return_value=httpx.Response(200, json={"total_usage": 0})
        )
        bp.probe(config)

    params = usage.calls[0].request.url.params
    assert params["start_date"] == "1970-01-01"
    assert params["end_date"]


def test_missing_hard_limit_is_none() -> None:
    config = _provider(preset="openai-billing")
    with respx.mock:
        respx.get("https://gw.example/dashboard/billing/subscription").mock(
            return_value=httpx.Response(200, json={"object": "billing_subscription"})
        )
        respx.get("https://gw.example/dashboard/billing/usage").mock(
            return_value=httpx.Response(200, json={"total_usage": 0})
        )
        assert bp.probe(config) is None


def test_deepseek_reads_currency_and_string_numbers() -> None:
    """官方把金额写成字符串（`"total_balance": "17.99"`），要能转成数字。"""
    config = _provider(preset="deepseek", unit="usd", base_url="https://api.deepseek.com")
    with respx.mock:
        respx.get("https://api.deepseek.com/user/balance").mock(
            return_value=httpx.Response(
                200,
                json={
                    "is_available": True,
                    "balance_infos": [
                        {"currency": "CNY", "total_balance": "17.99"},
                    ],
                },
            )
        )
        reading = bp.probe(config)

    assert reading is not None
    assert reading.amount == pytest.approx(17.99)
    # 单位以接口返回的 currency 为准，不信任配置里的默认值。
    assert reading.unit == "cny"


def test_deepseek_unknown_currency_falls_back_to_config() -> None:
    config = _provider(preset="deepseek", unit="usd", base_url="https://api.deepseek.com")
    with respx.mock:
        respx.get("https://api.deepseek.com/user/balance").mock(
            return_value=httpx.Response(
                200,
                json={"balance_infos": [{"currency": "EUR", "total_balance": 5}]},
            )
        )
        reading = bp.probe(config)

    assert reading is not None
    assert reading.unit == "usd"


def test_custom_reads_dotted_path_and_divides_by_per_unit() -> None:
    config = _provider(
        preset="custom",
        url="/api/credits",
        path="data.balance",
        per_unit=100.0,
        unit="usd",
    )
    with respx.mock:
        route = respx.get("https://gw.example/api/credits").mock(
            return_value=httpx.Response(200, json={"data": {"balance": 1234}})
        )
        reading = bp.probe(config)

    assert reading is not None
    assert reading.amount == pytest.approx(12.34)
    assert route.called


def test_custom_missing_path_is_none() -> None:
    """JSON 路径写错是最常见的配置错误：静默成 None，不能炸请求。"""
    config = _provider(preset="custom", url="/api/credits", path="data.balance")
    with respx.mock:
        respx.get("https://gw.example/api/credits").mock(
            return_value=httpx.Response(200, json={"data": {"credit": 1}})
        )
        assert bp.probe(config) is None


def test_custom_without_path_needs_a_bare_number() -> None:
    config = _provider(preset="custom", url="/credits", per_unit=1.0)
    with respx.mock:
        respx.get("https://gw.example/credits").mock(return_value=httpx.Response(200, json=42))
        assert bp.probe(config) is None


def test_no_balance_config_means_no_request() -> None:
    config = _provider()
    config.balance = None
    with respx.mock:
        route = respx.get("https://gw.example/dashboard/billing/subscription").mock(
            return_value=httpx.Response(200, json={})
        )
        assert bp.probe(config) is None
    assert not route.called


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, json={"error": "bad key"}),
        httpx.Response(500, text="boom"),
        httpx.Response(200, text="<html>login</html>"),
        httpx.Response(200, json={"hard_limit_usd": "not-a-number"}),
    ],
)
def test_probe_never_raises(response: httpx.Response) -> None:
    config = _provider(preset="openai-billing")
    with respx.mock:
        respx.get("https://gw.example/dashboard/billing/subscription").mock(return_value=response)
        assert bp.probe(config) is None


def test_cached_reuses_within_ttl_and_refreshes_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _provider()
    calls: list[float] = []

    def fake_probe(_config: ProviderConfig) -> bp.BalanceReading:
        calls.append(1.0)
        return bp.BalanceReading(provider_id="acme", amount=float(len(calls)), unit="usd", at=0.0)

    monkeypatch.setattr(bp, "probe", fake_probe)
    bp.reset_cache()

    first = bp.cached(config, ttl=10.0, now=100.0)
    second = bp.cached(config, ttl=10.0, now=105.0)
    third = bp.cached(config, ttl=10.0, now=111.0)

    assert first is not None and second is not None and third is not None
    assert len(calls) == 2
    assert first.amount == 1.0
    assert third.amount == 2.0


def test_cached_remembers_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    """失败也缓存：上游连不上时，别让每轮工具调用都吃一次 8 秒超时。"""
    config = _provider()
    calls: list[int] = []

    def fake_probe(_config: ProviderConfig) -> None:
        calls.append(1)

    monkeypatch.setattr(bp, "probe", fake_probe)
    bp.reset_cache()

    assert bp.cached(config, ttl=10.0, now=1.0) is None
    assert bp.cached(config, ttl=10.0, now=2.0) is None
    assert len(calls) == 1

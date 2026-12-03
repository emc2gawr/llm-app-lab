"""余额查询：把「这家 provider 还剩多少钱」变成一次 HTTP 请求。
预设：`openai-billing`（中转站 `/dashboard/billing/*`，剩余 = 额度 - 已用/100）、`deepseek`（官方 `/user/balance`）、`custom`（自填 URL + JSON 点路径）。
单位按 USD / CNY 分开记；`per_unit` 语义是「接口返回值 ÷ per_unit = 金额」；失败一律返回 None、从不抛异常。"""

from __future__ import annotations

import datetime as _dt
import threading
import time
from dataclasses import dataclass
from typing import Any, Final

import httpx

from lab.providers.store import BalanceConfig, ProviderConfig

#: 探余额超时：它跑在请求路径上（缓存未命中时）或后台线程里，8 秒已比正常账单接口慢一个数量级。
TIMEOUT_S: Final[float] = 8.0

#: before 快照缓存 10 秒：既省重复 HTTP，又不会让「刚充完值」在界面上迟迟不变。
CACHE_TTL_S: Final[float] = 10.0

PRESET_OPENAI_BILLING: Final[str] = "openai-billing"
PRESET_DEEPSEEK: Final[str] = "deepseek"
PRESET_CUSTOM: Final[str] = "custom"


@dataclass(frozen=True)
class BalanceReading:
    """一次成功的余额读数。`unit` 只用 `usd` / `cny`，不换算汇率。"""

    provider_id: str
    amount: float
    unit: str
    at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "amount": round(self.amount, 6),
            "unit": self.unit,
            "at": self.at,
        }


#: `provider_id -> (读数时刻, 读数或 None)`。None 也缓存：上游连不上时，
#: 不缓存会让每轮工具调用都重试一次 8 秒超时。
_cache: dict[str, tuple[float, BalanceReading | None]] = {}
_cache_lock = threading.Lock()


def reset_cache() -> None:
    """清空缓存；测试与「刚充完值想立刻看到」用（端点走 `probe` 不走缓存）。"""
    with _cache_lock:
        _cache.clear()


def cached(
    config: ProviderConfig,
    *,
    ttl: float = CACHE_TTL_S,
    now: float | None = None,
) -> BalanceReading | None:
    """带 TTL 的 `probe`。用在请求路径上，避免每轮工具调用都打一次外部接口。"""
    current = time.time() if now is None else now
    with _cache_lock:
        hit = _cache.get(config.id)
        if hit is not None and current - hit[0] < ttl:
            return hit[1]
    reading = probe(config)
    with _cache_lock:
        _cache[config.id] = (current, reading)
    return reading


def peek(config: ProviderConfig) -> BalanceReading | None:
    """只看缓存、不发请求；首字路径用这个，冷缓存交给后台线程去补。"""
    with _cache_lock:
        hit = _cache.get(config.id)
    return hit[1] if hit is not None else None


def probe(config: ProviderConfig) -> BalanceReading | None:
    """读一次这家 provider 的余额；没配查询、连不上、解析不出来都返回 None。"""
    balance = config.balance
    if balance is None:
        return None
    headers = {"Authorization": f"Bearer {config.api_key or 'not-required'}"}
    try:
        # 走系统代理：本机直连境外账单接口经常要十几秒，代理下不到 1 秒。
        # 不跟随重定向：302 到登录页会让「解析失败」变成一个更难查的 200。
        with httpx.Client(
            timeout=TIMEOUT_S,
            trust_env=True,
            follow_redirects=False,
        ) as client:
            reading = _probe_with(client, config, balance, headers)
    except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, ZeroDivisionError):
        return None
    return reading


def _probe_with(
    client: httpx.Client,
    config: ProviderConfig,
    balance: BalanceConfig,
    headers: dict[str, str],
) -> BalanceReading | None:
    if balance.preset == PRESET_OPENAI_BILLING:
        return _openai_billing(client, config, headers)
    if balance.preset == PRESET_DEEPSEEK:
        return _deepseek(client, config, balance, headers)
    return _custom(client, config, balance, headers)


def _root(base_url: str) -> str:
    """去掉末尾的 `/v1`：账单接口挂在网关根上，直接拼会得到 `/v1/dashboard/...` 404。"""
    base = base_url.rstrip("/")
    return base[: -len("/v1")] if base.endswith("/v1") else base


def _openai_billing(
    client: httpx.Client,
    config: ProviderConfig,
    headers: dict[str, str],
) -> BalanceReading | None:
    root = _root(config.base_url)
    # `hard_limit_usd` 是「这个 token 的总额度」，单位已经是美元。
    limit = _number(
        _get_json(client, f"{root}/dashboard/billing/subscription", headers),
        "hard_limit_usd",
    )
    if limit is None:
        # 拿不到额度就不必再问用量。
        return None
    # 用 epoch 到今天 ≈ 累计用量；显式给区间比赌默认值稳（不同中转站对缺省参数处理不一致）。
    today = _dt.date.today().isoformat()
    usage = _get_json(
        client,
        f"{root}/dashboard/billing/usage",
        headers,
        params={"start_date": "1970-01-01", "end_date": today},
    )
    used_cents = _number(usage, "total_usage", default=0.0)
    if used_cents is None:
        return None
    return BalanceReading(
        provider_id=config.id,
        amount=limit - used_cents / 100.0,
        unit="usd",
        at=time.time(),
    )


def _deepseek(
    client: httpx.Client,
    config: ProviderConfig,
    balance: BalanceConfig,
    headers: dict[str, str],
) -> BalanceReading | None:
    payload = _get_json(client, f"{_root(config.base_url)}/user/balance", headers)
    infos = payload.get("balance_infos")
    if not isinstance(infos, list) or not infos or not isinstance(infos[0], dict):
        return None
    first = infos[0]
    amount = _number(first, "total_balance")
    if amount is None:
        return None
    unit = str(first.get("currency") or balance.unit).strip().lower()
    return BalanceReading(
        provider_id=config.id,
        amount=amount,
        unit=unit if unit in {"usd", "cny"} else balance.unit,
        at=time.time(),
    )


def _custom(
    client: httpx.Client,
    config: ProviderConfig,
    balance: BalanceConfig,
    headers: dict[str, str],
) -> BalanceReading | None:
    root = _root(config.base_url)
    url = balance.url.strip()
    if not url:
        url = root
    elif not url.startswith(("http://", "https://")):
        url = f"{root}{url if url.startswith('/') else '/' + url}"
    payload = _get_json(client, url, headers)
    value = _pick(payload, balance.path) if balance.path else payload
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError("余额字段不是数字")
    amount = float(value) / balance.per_unit
    return BalanceReading(provider_id=config.id, amount=amount, unit=balance.unit, at=time.time())


def _get_json(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    *,
    params: dict[str, str] | None = None,
) -> dict[str, Any]:
    response = client.get(url, headers=headers, params=params)
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError("余额接口返回的不是对象")
    return body


def _number(source: dict[str, Any], key: str, *, default: float | None = None) -> float | None:
    """宽松取数：允许字符串数字（账单接口常把金额写成 `"12.34"`）。"""
    value = source.get(key, default)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pick(source: Any, path: str) -> Any:
    """按点路径取值：`data.balance`；中途缺失就返回 None（而不是 KeyError）。"""
    current = source
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


__all__ = [
    "CACHE_TTL_S",
    "PRESET_CUSTOM",
    "PRESET_DEEPSEEK",
    "PRESET_OPENAI_BILLING",
    "TIMEOUT_S",
    "BalanceReading",
    "cached",
    "probe",
    "reset_cache",
]

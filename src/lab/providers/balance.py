"""W13：余额查询 —— 把「这家 provider 还剩多少钱」变成一次 HTTP 请求。

为什么单独一个模块：

- `providers.store` 只做 JSON 读写、不联网。它被设置页与 `lab doctor` 在同步
  路径上调用，一次慢查询就能把界面卡住；
- `core.client` 不该知道各家账单接口长什么样（每家中转站都不同）；
- 「查询余额」按钮和请求钩子要共用同一套解析，写两份必然漂移。

三种预设（用户只需要选一个名字，不用读接口文档）：

- `openai-billing`：one-api / new-api 这类中转站的经典两段式 ——
  `GET {base}/dashboard/billing/subscription` 给总额度 `hard_limit_usd`，
  `GET {base}/dashboard/billing/usage` 给已用 `total_usage`（单位是**分**，
  这是 OpenAI 账单 API 的老习惯），剩余 = 额度 - 已用 / 100；
- `deepseek`：官方 `GET {base}/user/balance`，取 `balance_infos[0].total_balance`，
  单位看同一条里的 `currency`（`CNY` / `USD`）；
- `custom`：自己填 URL 与 JSON 点路径（例如 `data.balance`），`per_unit` 负责
  把「分」「点」这类最小单位换算成 1 元/1 美元。

**失败一律返回 None**，从不抛异常：探余额是旁路，它挂掉不能让聊天挂掉 ——
与审计「失败只记日志、不影响业务」是同一条取舍。代价是端点上只能报
「没拿到可解析的数值」，分不清是 401、超时还是 JSON 路径写错了；这是刻意
换来的，因为把上游错误正文回给浏览器容易带出 key 片段。
"""

from __future__ import annotations

import datetime as _dt
import threading
import time
from dataclasses import dataclass
from typing import Any, Final

import httpx

from lab.providers.store import BalanceConfig, ProviderConfig

#: 探余额的超时。它跑在请求路径上（before 那次缓存未命中时）或后台线程里，
#: 8 秒已经比任何一个正常账单接口慢一个数量级。
TIMEOUT_S: Final[float] = 8.0

#: before 快照的缓存时间。一次模型调用常常只花几十毫秒到几秒，连续几轮工具
#: 调用之间余额几乎不会变；10 秒既能省掉重复 HTTP，又不会让「刚充完值」
#: 在界面上迟迟不变。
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


#: `provider_id -> (读数的时刻, 读数或 None)`。None 也缓存：上游连不上时，
#: 不打缓存会让每一轮工具调用都重试一次 8 秒超时。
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


def probe(config: ProviderConfig) -> BalanceReading | None:
    """读一次这家 provider 的余额；没配查询、连不上、解析不出来都返回 None。"""
    balance = config.balance
    if balance is None:
        return None
    headers = {"Authorization": f"Bearer {config.api_key or 'not-required'}"}
    try:
        # trust_env=False：WSL 里的 http_proxy 会把发往本地/内网的请求也劫走
        # （与 `models:discover` 同一个理由）。不跟随重定向：302 到登录页
        # 会让「解析失败」变成一个更难查的 200。
        with httpx.Client(
            timeout=TIMEOUT_S,
            trust_env=False,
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
    """去掉末尾的 `/v1`：账单接口挂在网关根上，不在 `/v1` 下面。

    用户填 `https://gw.example/v1`（OpenAI 风格的习惯）是最常见的情况，
    直接拼会得到 `/v1/dashboard/billing/...` —— 404，而且看起来像「这家
    中转站不支持」。
    """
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
        # 拿不到额度就不必再问用量：省一次请求，也省一条「未 mock 的上游」。
        return None
    # usage 要一个时间范围；用 epoch 到今天 ≈ 累计用量。不同中转站对缺省
    # 参数的处理不一致（有的报 400），显式给区间比赌默认值稳。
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

"""自定义 provider 读写接口 + 模型目录（`/admin/providers`、`/v1/models`）。
GET 不回明文密钥；PATCH 空 `api_key` = 不改；写后清 `get_client` 缓存。
"""

from __future__ import annotations

import ipaddress
import time
from typing import Annotated, Any, Final, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, FastAPI, Path, status
from pydantic import BaseModel, Field

from lab import audit
from lab import balance as balance_store
from lab.api.auth import require_token
from lab.api.deps import get_client
from lab.core.budget import prompt_tokens as estimate_prompt_tokens
from lab.core.config import get_settings
from lab.core.cost import is_priced
from lab.core.errors import AppError, ConfigError
from lab.providers import balance as balance_probe
from lab.providers import store
from lab.providers.capabilities import capabilities_for
from lab.providers.registry import parse_model
from lab.providers.store import BalanceConfig, ProviderConfig

#: 问上游 `/models` 的超时：用户点了按钮在等，太长像卡死、太短对慢站不公平。
_DISCOVER_TIMEOUT_S = 10.0

#: 草稿态发现最多收这么多字节，防上游返回几百 MB 的 JSON 把进程撑爆。
_MAX_DISCOVER_BYTES: Final[int] = 1_000_000

#: 云厂商实例元数据地址：IMDS 不看 Authorization，只认「你从这台机器上来」，
#: 打过去等于把实例凭据发给不该拿到它的地方。
_METADATA_IPS: Final[frozenset[Any]] = frozenset(
    {
        ipaddress.IPv4Address("169.254.169.254"),
        ipaddress.IPv6Address("fd00:ec2::254"),
    }
)

#: 不能当 host 的值：空、`0.0.0.0`（连不到也常被当成通配）、`::`。
_UNUSABLE_HOSTS: Final[frozenset[str]] = frozenset({"", "0.0.0.0", "::", "[::]"})


class InvalidRequestError(AppError):
    """请求体里的某个值不合法（映射 422 `invalid_request`）。"""

    code = "invalid_request"


def _ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """把 host 解析成 IP 字面量；不是 IP 就返回 None。

    也认 `2852039166` / `0xA9FEA9FE` 这类整数写法 —— glibc 的 `getaddrinfo`
    会把纯数字 host 解释成 IPv4，只查点分十进制等于把绕过路径留着。
    """
    cleaned = host.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        pass
    try:
        if cleaned.isdigit():
            return ipaddress.IPv4Address(int(cleaned))
        if cleaned.lower().startswith("0x"):
            return ipaddress.IPv4Address(int(cleaned, 16))
    except ValueError:
        return None
    return None


def _is_metadata_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """是不是云元数据地址（含 `::ffff:169.254.169.254` 这种映射写法）。"""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip in _METADATA_IPS


def _discover_url(base_url: str, protocol: str) -> str:
    """拼「列出模型」的地址；`anthropic-messages` 的 base 自带 `/v1` 时不重复拼。"""
    base = base_url.rstrip("/")
    if protocol == store.PROTOCOL_ANTHROPIC:
        if base.endswith("/v1"):
            return f"{base}/models"
        return f"{base}/v1/models"
    return f"{base}/models"


def _discover_headers(protocol: str, api_key: str | None) -> dict[str, str]:
    """按协议选鉴权头：Anthropic 只认 `x-api-key` + `anthropic-version`，发 Bearer 会 401。"""
    if protocol == store.PROTOCOL_ANTHROPIC:
        return {
            "x-api-key": api_key or "not-required",
            "anthropic-version": "2023-06-01",
        }
    return {"Authorization": f"Bearer {api_key or 'not-required'}"}


def _validate_draft_base_url(raw: str) -> str:
    """校验草稿态发现的 base_url，返回去掉尾部斜杠的规范形式；只做静态检查，不发请求。

    护栏：scheme 只允许 http/https；host 不能为空、`0.0.0.0`、`::`；host 解析成
    IP 后不能是云元数据地址。**不禁** 127.0.0.1 与内网段 —— 本项目的核心用法
    就是连本机 LM Studio，防的是误填 IMDS 地址导致实例凭据外发。DNS 名字不做
    解析校验：rebinding 挡不住，且会把「连不上」的原因搞成两段。
    """
    candidate = raw.strip()
    if not candidate:
        raise InvalidRequestError("base_url 不能为空")
    parts = urlsplit(candidate)
    if parts.scheme not in ("http", "https"):
        raise InvalidRequestError(
            f"base_url 必须以 http:// 或 https:// 开头，收到 {parts.scheme or '(没有协议)'}",
            detail="model discovery 用 POST 只是为了不被缓存，协议本身仍然必须是 HTTP(S)",
        )
    host = parts.hostname or ""
    if host.strip().lower() in _UNUSABLE_HOSTS:
        raise InvalidRequestError(
            f"base_url 里的 host 不可用: {host or '(空)'}",
            detail="需要一个真实可达的主机名或 IP",
        )
    ip = _ip_literal(host)
    if ip is not None and _is_metadata_ip(ip):
        raise InvalidRequestError(
            "base_url 指向了云厂商的实例元数据地址，拒绝访问",
            detail=(
                "这个地址背后的 IMDS 不看 Authorization 头，只认请求来自本机；"
                "把请求发过去等于把实例凭据交出去。请填模型服务自己的地址。"
            ),
        )
    return candidate.rstrip("/")


class ProviderInputError(AppError):
    """用户填的 provider 字段不合法（格式、地址、协议）。"""

    code = "invalid_provider"


class ProviderConflictError(AppError):
    """同 id 的 provider 已存在。"""

    code = "provider_conflict"


class ProviderNotFoundError(AppError):
    """按 id 找不到 provider。"""

    code = "provider_not_found"


class BalanceIn(BaseModel):
    """余额查询配置（可选子对象）。"""

    preset: str = Field(
        default="openai-billing",
        description="余额查询方式：openai-billing（one-api / new-api 类中转站）、"
        "deepseek（官方 /user/balance）、custom（自填 URL 与 JSON 点路径）",
    )
    unit: str = Field(default="usd", description="余额单位：usd 或 cny（不换算汇率）")
    url: str = Field(default="", description="仅 custom：余额接口地址；相对路径会拼 base_url")
    path: str = Field(default="", description="仅 custom：JSON 点路径，例如 data.balance")
    per_unit: float = Field(
        default=1.0, gt=0, description="返回值 ÷ per_unit = 金额（分→美元用 100）"
    )

    def to_config(self) -> BalanceConfig:
        return BalanceConfig(
            preset=self.preset,
            unit=self.unit,
            url=self.url,
            path=self.path,
            per_unit=self.per_unit,
        )


class ProviderIn(BaseModel):
    """新建 provider 的请求体。"""

    id: str = Field(description="provider 标识，同时是模型前缀")
    label: str = Field(default="", description="显示名；留空用 id")
    base_url: str = Field(description="OpenAI 兼容基地址，例如 https://gateway.example/v1")
    protocol: str = Field(
        default="openai-chat",
        description="API 协议：openai-chat（/chat/completions）或 anthropic-messages（/v1/messages）",
    )
    api_key: str = Field(default="", description="API 密钥；PATCH 时留空表示不改")
    models: list[str] = Field(default_factory=list, description="模型 id 列表")
    balance: BalanceIn | None = Field(
        default=None,
        description="可选的余额查询配置；不传 = 不查询（请求前后都不会打外部接口）",
    )


class ProviderPatch(BaseModel):
    """PATCH 请求体：所有字段可选，只改传了的。"""

    label: str | None = None
    base_url: str | None = None
    protocol: str | None = None
    api_key: str | None = None
    models: list[str] | None = None
    #: `None` 与「没传」语义不同：没传 = 保持原值，传 null = 关掉余额查询。
    #: 区分靠 `model_fields_set`（见 `update_provider`）。
    balance: BalanceIn | None = None


class ProviderOrderIn(BaseModel):
    """`PUT /admin/providers/order` 的请求体：全部 provider 的新顺序。"""

    ids: list[str] = Field(description="全部 provider 的 id，顺序即展示顺序")


class ModelEntry(BaseModel):
    """`/v1/models` 的一行。字段对齐 OpenAI 的 Model 对象（子集）。"""

    id: str
    object: str = "model"
    owned_by: str
    #: 价格表里有没有这个模型。前端据此把成本显示成金额或「未知」，
    #: 而不是一个看起来确定的 $0.000000。
    priced: bool = False
    #: 协议层能力位（不是模型能力）：客户端据此决定要不要展示工具/思考开关。
    capabilities: dict[str, bool] = Field(default_factory=dict)
    #: 声明的上下文窗口；模型级差异不猜，统一用 `MODEL_CONTEXT_TOKENS`。
    context_length: int | None = None


class ModelListResponse(BaseModel):
    object: str = "list"
    data: list[ModelEntry]


class ModelCapacityIn(BaseModel):
    """容量估算请求：用本地 token 估算，不打上游。"""

    model: Annotated[str, Field(min_length=1, max_length=256)]
    messages: list[dict[str, Any]] = Field(default_factory=list)
    max_tokens: Annotated[int, Field(gt=0)] | None = None


class ModelCapacityOut(BaseModel):
    """`available=False` 表示估不了（模型未知），不是「放不下」；`reason` 说明原因。"""

    model: str
    available: bool
    fits: bool
    reason: Literal["unknown_model", "context_exceeded"] | None = None
    context_length: int | None = None
    prompt_tokens: int | None = None
    reserved_completion_tokens: int = 0


class DraftDiscoverInput(BaseModel):
    """草稿态发现：拿还没保存的地址与密钥问一次 `/models`。

    `api_key` 用完即弃：不落盘、不回显、不进日志，所以用普通 `str` 而非 `SecretStr`。
    """

    base_url: Annotated[str, Field(min_length=1, max_length=2048)]
    protocol: str = "openai-chat"
    api_key: str | None = None


class DiscoverResponse(BaseModel):
    """上游 `/models` 的代理结果。`error` 非空表示没问到（密钥/地址不对）。"""

    models: list[str] = Field(default_factory=list)
    error: str | None = None


def _validate(config: ProviderConfig) -> None:
    """跑 `store` 校验，把 `ConfigError`（→500）翻成 `ProviderInputError`（→422）。"""
    try:
        config.validate()
    except ConfigError as exc:
        raise ProviderInputError(exc.message, detail=exc.detail) from exc


def _require(provider_id: str) -> ProviderConfig:
    config = store.get_one(provider_id)
    if config is None:
        raise ProviderNotFoundError(f"provider 不存在: {provider_id}")
    return config


def _merged_models() -> list[ModelEntry]:
    """已配置 provider 的模型清单；空列表是正常状态（新装应用还没配）。"""
    context_length = get_settings().model_context_tokens
    entries: list[ModelEntry] = []
    for config in store.load_all():
        capabilities = capabilities_for(config.protocol).as_dict()
        for name in config.models:
            full = f"{config.id}/{name}"
            entries.append(
                ModelEntry(
                    id=full,
                    owned_by=config.id,
                    priced=is_priced(full),
                    capabilities=capabilities,
                    context_length=context_length,
                )
            )
    return entries


def register_provider_routes(app: FastAPI) -> None:
    """把 `/admin/providers` 与 `/v1/models` 挂到应用上。"""

    @app.get(
        "/v1/models",
        response_model=ModelListResponse,
        tags=["chat"],
        summary="可用模型列表（设置页里配置的 provider）",
        dependencies=[Depends(require_token)],
    )
    def list_models() -> ModelListResponse:
        """给对话页的模型选择器用。"""
        return ModelListResponse(data=_merged_models())

    @app.post(
        "/v1/models/capacity",
        response_model=ModelCapacityOut,
        tags=["chat"],
        summary="发送前估算这轮放不放得下（本地估算，不打上游）",
        dependencies=[Depends(require_token)],
    )
    def model_capacity(payload: ModelCapacityIn) -> ModelCapacityOut:
        """模型未知时 `available=false`；估算偏保守，宁可早拒。"""
        try:
            parse_model(payload.model)
        except ConfigError:
            return ModelCapacityOut(
                model=payload.model, available=False, fits=False, reason="unknown_model"
            )
        context_length = get_settings().model_context_tokens
        used = estimate_prompt_tokens([dict(message) for message in payload.messages])
        reserved = payload.max_tokens or 0
        fits = used + reserved <= context_length
        return ModelCapacityOut(
            model=payload.model,
            available=True,
            fits=fits,
            reason=None if fits else "context_exceeded",
            context_length=context_length,
            prompt_tokens=used,
            reserved_completion_tokens=reserved,
        )

    @app.get(
        "/admin/providers",
        tags=["admin"],
        summary="自定义 provider 列表（不含密钥明文）",
        dependencies=[Depends(require_token)],
    )
    def list_providers() -> dict[str, Any]:
        return {
            "providers": [config.to_public() for config in store.load_all()],
            # 让前端就地校验「这个名字不能用」，不用把规则复制一份到 TS 里。
            "reserved_ids": sorted(store.RESERVED_IDS),
            "protocols": sorted(store.SUPPORTED_PROTOCOLS),
            "max_models": store.MAX_MODELS,
        }

    @app.put(
        "/admin/providers/order",
        tags=["admin"],
        summary="调整渠道展示顺序（数组顺序即顺序）",
        dependencies=[Depends(require_token)],
    )
    def reorder_providers(payload: ProviderOrderIn) -> dict[str, Any]:
        """整份重排：`ids` 必须恰好是当前全部 provider 一次。

        整份顺序是幂等的（相对移动指令会互相踩），写盘也是整份原子替换。
        """
        try:
            ordered = store.reorder([item.strip() for item in payload.ids])
        except ConfigError as exc:
            # 用户输入问题回 422（invalid_provider）而不是 500；三条校验都由 store.reorder 抛。
            raise ProviderInputError(exc.message, detail=exc.detail) from exc
        get_client.cache_clear()
        audit.record(
            "config.change",
            outcome="ok",
            target="providers-order",
            detail="调整渠道顺序：" + " → ".join(config.id for config in ordered),
            data={"order": [config.id for config in ordered]},
        )
        return {"providers": [config.to_public() for config in ordered]}

    @app.post(
        "/admin/providers",
        status_code=status.HTTP_201_CREATED,
        tags=["admin"],
        summary="新建自定义 provider",
        dependencies=[Depends(require_token)],
    )
    def create_provider(payload: ProviderIn) -> dict[str, Any]:
        config = ProviderConfig(
            id=payload.id.strip(),
            label=payload.label,
            base_url=payload.base_url,
            protocol=payload.protocol,
            api_key=payload.api_key.strip(),
            models=list(payload.models),
            balance=payload.balance.to_config() if payload.balance is not None else None,
        )
        _validate(config)
        # 先校验再查重：id 格式错时报「格式不对」比报「已存在」更有用。
        # 查重必须在 upsert 之前 —— `upsert` 遇到同 id 是整体替换，会悄悄覆盖别人的密钥。
        if store.get_one(config.id) is not None:
            raise ProviderConflictError(
                f"provider 已存在: {config.id}",
                detail="要改它请用 PATCH，或先删除再重建",
            )
        store.upsert(config)
        get_client.cache_clear()
        fields = sorted(payload.model_fields_set)
        audit.record(
            "config.change",
            outcome="ok",
            target=config.id,
            detail=(
                f"新建渠道 {config.id}（字段：{'、'.join(fields)}）"
                if fields
                else f"新建渠道 {config.id}（无字段）"
            )
            + ("" if config.api_key else "；未设置密钥"),
            # 只记字段名与密钥「有没有设置」，绝不记值（红线：审计不许记密钥）。
            data={"fields": fields, "api_key": "set" if config.api_key else "unchanged"},
        )
        return {"provider": config.to_public()}

    @app.patch(
        "/admin/providers/{provider_id}",
        tags=["admin"],
        summary="修改自定义 provider（api_key 留空=不改）",
        dependencies=[Depends(require_token)],
    )
    def update_provider(
        payload: ProviderPatch,
        provider_id: Annotated[str, Path(description="provider id")],
    ) -> dict[str, Any]:
        existing = _require(provider_id)
        new_key = (payload.api_key or "").strip()
        merged = ProviderConfig(
            id=existing.id,
            label=payload.label if payload.label is not None else existing.label,
            base_url=payload.base_url if payload.base_url is not None else existing.base_url,
            protocol=payload.protocol if payload.protocol is not None else existing.protocol,
            # 关键：只写不读的落点。`None` 与空串都表示「不动原密钥」，
            # 所以想真的清掉密钥得删掉 provider 重建 —— 这是有意的摩擦。
            api_key=new_key or existing.api_key,
            models=list(payload.models) if payload.models is not None else existing.models,
            created_at=existing.created_at,
            # 用 `model_fields_set` 区分「键没出现」与「键为 null」：
            # 前者保持原配置，后者才是「关掉余额查询」。
            balance=(
                (payload.balance.to_config() if payload.balance is not None else None)
                if "balance" in payload.model_fields_set
                else existing.balance
            ),
        )
        _validate(merged)
        store.upsert(merged)
        get_client.cache_clear()
        fields = sorted(payload.model_fields_set)
        audit.record(
            "config.change",
            outcome="ok",
            target=merged.id,
            detail=(
                f"修改渠道 {merged.id}（字段：{'、'.join(fields)}）"
                if fields
                else f"修改渠道 {merged.id}（空提交）"
            ),
            # api_key 留空 = 不改（`provider_routes` 的既有语义），
            # 这里如实区分「这次提交换了密钥」与「没动密钥」。
            data={"fields": fields, "api_key": "set" if new_key else "unchanged"},
        )
        return {"provider": merged.to_public()}

    @app.delete(
        "/admin/providers/{provider_id}",
        tags=["admin"],
        summary="删除自定义 provider",
        dependencies=[Depends(require_token)],
    )
    def delete_provider(
        provider_id: Annotated[str, Path(description="provider id")],
    ) -> dict[str, Any]:
        existing = store.get_one(provider_id)
        if not store.delete(provider_id):
            raise ProviderNotFoundError(f"provider 不存在: {provider_id}")
        get_client.cache_clear()
        audit.record(
            "config.change",
            outcome="ok",
            target=provider_id,
            detail=f"删除渠道 {provider_id}"
            + (f"（原有 {len(existing.models)} 个模型）" if existing is not None else ""),
            data={"fields": []},
        )
        return {"deleted": provider_id}

    @app.get(
        "/admin/providers/{provider_id}/balance",
        tags=["admin"],
        summary="查一次该 provider 的余额（不打缓存，按钮点一次问一次）",
        dependencies=[Depends(require_token)],
    )
    def get_provider_balance(
        provider_id: Annotated[str, Path(description="provider id")],
    ) -> dict[str, Any]:
        """读一次余额并把读数落进快照表（读操作落库，曲线/差值都靠快照）。

        失败不是 5xx，而是 `ok: false` + 一句人话：余额查询是旁路，地址写错不该
        让设置页弹「服务器错误」。
        """
        config = _require(provider_id)
        if config.balance is None:
            return {
                "provider_id": provider_id,
                "configured": False,
                "ok": False,
                "detail": "这个 provider 还没配置余额查询",
            }
        reading = balance_probe.probe(config)
        if reading is None:
            return {
                "provider_id": provider_id,
                "configured": True,
                "ok": False,
                "detail": "余额接口没有返回可解析的数值（地址、密钥或 JSON 路径不对）",
            }
        balance_store.record_safely(
            provider_id,
            unit=reading.unit,
            kind="manual",
            amount=reading.amount,
        )
        return {
            "provider_id": provider_id,
            "configured": True,
            "ok": True,
            "amount": round(reading.amount, 6),
            "unit": reading.unit,
            "at": reading.at,
        }

    @app.get(
        "/admin/balance",
        tags=["admin"],
        summary="配置了余额查询的 provider 的余额概览（读快照，不打外部接口）",
        dependencies=[Depends(require_token)],
    )
    def get_balance(
        window_hours: Annotated[int, Field(ge=1, le=720, description="统计窗口（小时）")] = 24,
    ) -> dict[str, Any]:
        """只读本地快照，**故意不现查**（页面加载会调；要新鲜读数用单家查询）。"""
        since = time.time() - window_hours * 3600
        providers: list[dict[str, Any]] = []
        for config in store.load_all():
            if config.balance is None:
                continue
            last = balance_store.latest(config.id)
            spend = balance_store.window(config.id, since=since)
            providers.append(
                {
                    "provider_id": config.id,
                    "label": config.label,
                    "unit": config.balance.unit,
                    "latest_amount": last["amount"] if last else None,
                    "latest_at": last["at"] if last else None,
                    "window": spend,
                }
            )
        return {
            "window_hours": window_hours,
            "providers": providers,
            "recent": balance_store.paired(limit=20),
        }

    @app.post(
        "/admin/providers/{provider_id}/models:discover",
        response_model=DiscoverResponse,
        tags=["admin"],
        summary="向该 provider 的 /models 拉一次可用模型",
        dependencies=[Depends(require_token)],
    )
    def discover_models(
        provider_id: Annotated[str, Path(description="provider id")],
    ) -> DiscoverResponse:
        """代理上游 `GET {base_url}/models`；用 POST 是因为它有外部副作用且响应不该被缓存。"""
        config = _require(provider_id)
        url = _discover_url(config.base_url, config.protocol)
        headers = _discover_headers(config.protocol, config.api_key)
        try:
            # trust_env=False：WSL 里 http_proxy 会把发往内网/本地的请求也劫走。
            with httpx.Client(timeout=_DISCOVER_TIMEOUT_S, trust_env=False) as client:
                resp = client.get(url, headers=headers)
                resp.raise_for_status()
                body = resp.json()
        except httpx.HTTPStatusError as exc:
            return DiscoverResponse(error=f"上游返回 {exc.response.status_code}")
        except httpx.HTTPError as exc:
            return DiscoverResponse(error=f"连不上该地址: {exc.__class__.__name__}")
        except ValueError:
            return DiscoverResponse(error="上游返回的不是 JSON")

        raw_items = body.get("data") if isinstance(body, dict) else None
        if not isinstance(raw_items, list):
            return DiscoverResponse(error="上游 /models 响应里没有 data 数组")
        ids = [
            item["id"]
            for item in raw_items
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        ]
        return DiscoverResponse(models=ids[: store.MAX_MODELS])

    @app.post(
        "/admin/providers/models:discover",
        response_model=DiscoverResponse,
        tags=["admin"],
        summary="用还没保存的地址与密钥拉一次模型列表（不落盘）",
        dependencies=[Depends(require_token)],
    )
    def discover_draft_models(body: DraftDiscoverInput) -> DiscoverResponse:
        """问一次 `GET {base_url}/models`，不落盘、不回显密钥、不进日志。

        请求本身写错（协议不对、指向元数据地址）用 422；上游不给数据用 `error` 字段。
        """
        if body.protocol not in store.SUPPORTED_PROTOCOLS:
            raise InvalidRequestError(
                f"不支持的 API 协议: {body.protocol}",
                detail=f"目前只支持：{', '.join(sorted(store.SUPPORTED_PROTOCOLS))}",
            )
        base_url = _validate_draft_base_url(body.base_url)
        url = _discover_url(base_url, body.protocol)
        headers = _discover_headers(body.protocol, body.api_key)
        try:
            with httpx.Client(
                timeout=_DISCOVER_TIMEOUT_S,
                trust_env=False,
                # follow_redirects=False（httpx 的默认值，显式写出来是因为它是护栏的一部分）：
                # 一个 302 到 `http://169.254.169.254/...` 就能绕过上面的静态检查。
                follow_redirects=False,
            ) as client:
                resp = client.get(url, headers=headers)
                resp.raise_for_status()
                body_bytes = resp.content
        except httpx.HTTPStatusError as exc:
            return DiscoverResponse(error=f"上游返回 {exc.response.status_code}")
        except httpx.HTTPError as exc:
            return DiscoverResponse(error=f"连不上该地址: {exc.__class__.__name__}")
        if len(body_bytes) > _MAX_DISCOVER_BYTES:
            return DiscoverResponse(
                error=f"上游响应过大（{len(body_bytes)} 字节，上限 {_MAX_DISCOVER_BYTES}）"
            )
        try:
            payload = resp.json()
        except ValueError:
            return DiscoverResponse(error="上游返回的不是 JSON")
        raw_items = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(raw_items, list):
            return DiscoverResponse(error="上游 /models 响应里没有 data 数组")
        ids = [
            item["id"]
            for item in raw_items
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        ]
        return DiscoverResponse(models=ids[: store.MAX_MODELS])


__all__ = [
    "DiscoverResponse",
    "DraftDiscoverInput",
    "InvalidRequestError",
    "ModelEntry",
    "ModelListResponse",
    "ProviderConflictError",
    "ProviderIn",
    "ProviderInputError",
    "ProviderNotFoundError",
    "ProviderPatch",
    "register_provider_routes",
]

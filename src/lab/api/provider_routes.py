"""W6.5 二期：自定义 provider 的读写接口 + 合并模型目录。

为什么独立成 `register_provider_routes(app)`：照 `register_rag_routes` /
`register_ask_routes` 的既定模式，`create_app()` 里只加一行。

四条设计约束（都来自「密钥只写不读」这一条底线）：

1. **GET 永不回传明文密钥**。`ProviderConfig.to_public()` 只给 `has_key` 与
   `key_hint`（末四位）。前端渲染成 `sk-…a1b2`，用户能认出「填过哪个」但拿不回原文。
   想换密钥 = 重填一次，没有「查看」按钮。
2. **PATCH 里 `api_key` 缺省 / 空串 = 不改**。这是唯一能避免「编辑显示名时把密钥
   清空」的做法：如果 PATCH 的密钥是必填，前端就必须先拿到原值才能提交，
   等于逼我们回传明文。
3. **写操作后清 `get_client` 缓存**。`deps.get_client` 是 `lru_cache(maxsize=1)`，
   `from_providers()` 已经把自定义 provider 的模型展开成 deployment；不清缓存的话
   「界面里新建了 provider，聊天还是说未知模型」，只能重启进程。
4. **发现模型是代理，不是服务端代持**。`models:discover` 拿**已保存的**密钥去问上游
   `GET {base_url}/models`，把 id 列表原样返回、不落盘 —— 落盘的是用户点保存时提交的
   那份列表。这样「上游加了个模型」不需要我们改代码，也不需要猜。

`/v1/models` 是给对话页模型选择器用的：内置（`.env` 指定的那个）+ 运行期自定义，
一条 GET 拿全。

错误码为什么不直接用 `ConfigError`：`ConfigError` 在 `api/errors.py` 里映射成 **500**，
语义是「服务端配置坏了」。而设置页里填错一个 URL 是用户输入问题，必须是 422；
重名是 409；找不到是 404。三个都单独建类，而不是在路由里 `raise HTTPException`——
后者会绕开统一错误体（`{"error": {"code", "message", "request_id"}}`），
前端就得为这几个接口写第二套错误解析。
"""

from __future__ import annotations

import ipaddress
import time
from typing import Annotated, Any, Final
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, FastAPI, Path, status
from pydantic import BaseModel, Field

from lab import audit
from lab import balance as balance_store
from lab.api.auth import require_token
from lab.api.deps import get_client
from lab.core.cost import is_priced
from lab.core.errors import AppError, ConfigError
from lab.providers import balance as balance_probe
from lab.providers import store
from lab.providers.store import BalanceConfig, ProviderConfig

#: 问上游 `/models` 的超时。给 10 秒：这个动作是「用户点了按钮在等」，
#: 太长会让界面看起来卡死，太短则对慢的中转站不公平。
_DISCOVER_TIMEOUT_S = 10.0

#: 草稿态发现时最多收多少字节的上游响应。正常 `/models` 只有几 KB；
#: 这个上限防的是「上游返回一个几百 MB 的 JSON 把我们撑爆」——
#: 超了就报错，不解析。与 `store.MAX_MODELS` 的 200 条是两个不同的闸门：
#: 一个限字节，一个限条目，都必要。
_MAX_DISCOVER_BYTES: Final[int] = 1_000_000

#: 云厂商的实例元数据地址。这些地址背后的 `IMDS` 不看 Authorization 头，
#: 只认「你从这台机器上来」，所以把用户填的 URL 打过去等于把实例凭据
#: 发给了一个不该拿到它的地方（响应里可能有 token）。
_METADATA_IPS: Final[frozenset[Any]] = frozenset(
    {
        ipaddress.IPv4Address("169.254.169.254"),
        ipaddress.IPv6Address("fd00:ec2::254"),
    }
)

#: 不能当 host 的值：空、`0.0.0.0`（连不到也常被当成通配）、`::`。
_UNUSABLE_HOSTS: Final[frozenset[str]] = frozenset({"", "0.0.0.0", "::", "[::]"})


class InvalidRequestError(AppError):
    """请求体里的某个值不合法，且不属于某个业务对象。

    复用 `invalid_request` 这个已有错误码（`api/errors.py` 里映射 422，与
    `RequestValidationError` 的默认码一致），不新增码：前端已经按 422 处理
    「请求写错了」，多一个码只会多一条分支。单独建类仍然必要 —— 在路由里
    `raise HTTPException(422)` 会绕开统一错误体。
    """

    code = "invalid_request"


def _ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """把 host 解析成 IP 字面量；不是 IP 就返回 None。

    除了标准写法，还认 `2852039166` / `0xA9FEA9FE` 这类**整数写法**：
    glibc 的 `getaddrinfo` 会把纯数字 host 解释成 IPv4，所以
    `http://2852039166/` 真的能打到 `169.254.169.254`。只查点分十进制等于
    把这条绕过路径留着。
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
    """拼「列出模型」的地址。

    - `openai-chat`：`GET {base}/models`（OpenAI 兼容，DeepSeek / vLLM / 中转站同款）
    - `anthropic-messages`：`GET {base}/v1/models`，且 base 自带 `/v1` 时不能重复拼

    与 `AnthropicProvider.messages_url()` 同样按结尾判断：用户填
    `https://api.anthropic.com` 和 `https://api.anthropic.com/v1` 都该能用。
    """
    base = base_url.rstrip("/")
    if protocol == store.PROTOCOL_ANTHROPIC:
        if base.endswith("/v1"):
            return f"{base}/models"
        return f"{base}/v1/models"
    return f"{base}/models"


def _discover_headers(protocol: str, api_key: str | None) -> dict[str, str]:
    """按协议选鉴权头。

    Anthropic 只认 `x-api-key` + `anthropic-version`；发 `Authorization: Bearer`
    会被当成没带凭据（401），排查时看起来像「密钥错了」。
    """
    if protocol == store.PROTOCOL_ANTHROPIC:
        return {
            "x-api-key": api_key or "not-required",
            "anthropic-version": "2023-06-01",
        }
    return {"Authorization": f"Bearer {api_key or 'not-required'}"}


def _validate_draft_base_url(raw: str) -> str:
    """校验「草稿态发现」用的 base_url，返回去掉尾部斜杠的规范形式。

    **只做静态检查，不发任何请求**（否则就成了「用一个请求去探另一个地址」）。
    三道护栏：

    1. scheme 只能是 http / https（`file:`、`gopher:`、`data:` 一律拒）；
    2. host 不能为空 / 不能是 `0.0.0.0` / `::`；
    3. host 解析成 IP 后不能是云元数据地址。

    **特意不禁 127.0.0.1 与内网段**。这个项目的核心用法就是连本机的 LM Studio
    （`http://127.0.0.1:1234/v1`），禁掉它等于把主要场景干掉了。取舍讲清楚：
    本项目是单机自托管工具，后端与用户在同一台机器上，前端本来就能直接打
    `127.0.0.1:1234`；这里防的是**误填云元数据地址导致把实例凭据发出去**，
    不是防本机访问。真要多租户，这个函数得换成「出口白名单 + 固定解析结果」，
    那是另一个量级的工程，不该顺手塞进这里。

    也不对 DNS 名字做解析校验：解析结果可以被 rebinding 换掉，静态检查挡不住，
    而每次发现都先解析一遍会把「连不上」的原因搞成两段。IP 字面量已经覆盖了
    元数据地址的真实写法。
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
    """余额查询配置（可选子对象）。

    为什么单独建模型而不是 `dict[str, Any]`：用户在表单里填 `per_unit` 时
    可能提交 `"abc"`，Pydantic 会直接 422 并指出是哪个字段 —— 比在
    `store.validate()` 里手工 `float()` 再抛 422 少一层翻译。
    """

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


class ModelListResponse(BaseModel):
    object: str = "list"
    data: list[ModelEntry]


class DraftDiscoverInput(BaseModel):
    """草稿态发现：拿**还没保存**的地址与密钥去问一次 `/models`。

    `api_key` 在这里是普通 `str` 而不是 `SecretStr`：它不会被落盘、不会被
    回显、不会进日志（本模块没有一行日志会碰它），用完即弃；`SecretStr` 的价值
    （防止 `repr()` 泄露）在这个函数里体现不出来，反而让 `httpx` 那行要多一次
    `get_secret_value()`。真正需要防的是「别把它写进 `data/providers.json`」，
    那是保存路径的事，不是这里的事。
    """

    base_url: Annotated[str, Field(min_length=1, max_length=2048)]
    protocol: str = "openai-chat"
    api_key: str | None = None


class DiscoverResponse(BaseModel):
    """上游 `/models` 的代理结果。`error` 非空表示没问到（密钥/地址不对）。"""

    models: list[str] = Field(default_factory=list)
    error: str | None = None


def _validate(config: ProviderConfig) -> None:
    """跑 `store` 的校验，但把 `ConfigError`（→500）翻译成 `ProviderInputError`（→422）。

    `store.ProviderConfig.validate()` 自己抛 `ConfigError` 是对的：它不知道调用方是
    命令行、脚本还是 HTTP 路由。翻译责任交给知道的那一层。
    """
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
    """已配置 provider 的模型清单（W12 起不再有 `.env` 那一条）。

    空列表是**正常状态**：新装的应用一个 provider 都没有，前端据此显示
    「去设置页添加模型提供商」的空态，而不是报错。
    """
    entries: list[ModelEntry] = []
    for config in store.load_all():
        for name in config.models:
            full = f"{config.id}/{name}"
            entries.append(ModelEntry(id=full, owned_by=config.id, priced=is_priced(full)))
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
        """整份重排：请求里的 `ids` 必须恰好是当前全部 provider 一次。

        为什么不用「把 A 挪到 B 前面」：两个人同时操作时相对指令会互相踩，
        而整份顺序是幂等的；写盘也是整份原子替换，不存在中间态。
        """
        try:
            ordered = store.reorder([item.strip() for item in payload.ids])
        except ConfigError as exc:
            # 和 ProviderIn 的字段校验同一条出口：用户输入问题回 422（invalid_provider），
            # 不是 500；三条校验（未知 / 缺 / 重复）都由 store.reorder 抛 ConfigError。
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
        # 但查重必须在 upsert 之前 —— `upsert` 遇到同 id 是**整体替换**，
        # 直接放过去就会把另一个 provider 的密钥悄悄覆盖掉。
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
        """读一次余额并把读数落进快照表。

        **读操作落库**是有意的：界面上的曲线/窗口差值都由快照表支撑，
        用户手动点「查询余额」得到的那个点当然也该进曲线 —— 否则他刚查过
        的钱数在别处看不到，只会以为查询没生效。

        失败不是 5xx，而是 `ok: false` + 一句人话：余额查询是旁路，
        地址写错不该让设置页弹「服务器错误」。代价是错误原因无法细分
        （见 `providers.balance.probe` 的取舍说明）。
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
        """只读本地快照。**故意不现查**：这个端点会在页面加载时被调，
        一次现查就是 N 个 8 秒超时；想要新鲜读数去点单家的「查询余额」。
        """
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
        """代理上游 `GET {base_url}/models`。

        为什么这个读操作写成 POST：它对外部世界可能有副作用（消耗一次上游配额），
        而且响应不该被任何中间层缓存；用 POST 同时解决这两点。
        """
        config = _require(provider_id)
        url = _discover_url(config.base_url, config.protocol)
        headers = _discover_headers(config.protocol, config.api_key)
        try:
            # trust_env=False：WSL 里 http_proxy 会把发往内网/本地的请求也劫走
            # （见 `src/lab/rag/embedding/local.py` 模块 docstring 第 4 条）。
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
        """问一次 `GET {base_url}/models`，**不落盘、不回显密钥、不进日志**。

        为什么需要这个端点：新建 provider 时用户先得知道「这个地址到底提供哪些
        模型」才能填 `models`。已保存的 provider 有 `{provider_id}/models:discover`，
        但草稿态还没有 id，又不该为了试一下就先存一个半成品。

        什么时候该拒、什么时候该返回 `error`：**请求本身写错了**（协议不对、
        指向元数据地址）用 422 拒掉，因为重试没意义；**上游不给数据**用
        `{"models": [], "error": "..."}`，因为用户改地址就能重试。与
        `{provider_id}/models:discover` 的返回形状完全一致，前端一套代码两处用。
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

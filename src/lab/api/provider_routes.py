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
   `from_env()` 已经把自定义 provider 的模型展开成 deployment；不清缓存的话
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

from typing import Annotated, Any

import httpx
from fastapi import Depends, FastAPI, Path, status
from pydantic import BaseModel, Field

from lab.api.auth import require_token
from lab.api.deps import get_client
from lab.core.config import get_settings
from lab.core.cost import is_priced
from lab.core.errors import AppError, ConfigError
from lab.providers import store
from lab.providers.store import ProviderConfig

#: 问上游 `/models` 的超时。给 10 秒：这个动作是「用户点了按钮在等」，
#: 太长会让界面看起来卡死，太短则对慢的中转站不公平。
_DISCOVER_TIMEOUT_S = 10.0


class ProviderInputError(AppError):
    """用户填的 provider 字段不合法（格式、地址、协议）。"""

    code = "invalid_provider"


class ProviderConflictError(AppError):
    """同 id 的 provider 已存在。"""

    code = "provider_conflict"


class ProviderNotFoundError(AppError):
    """按 id 找不到 provider。"""

    code = "provider_not_found"


class ProviderIn(BaseModel):
    """新建 provider 的请求体。"""

    id: str = Field(description="provider 标识，同时是模型前缀")
    label: str = Field(default="", description="显示名；留空用 id")
    base_url: str = Field(description="OpenAI 兼容基地址，例如 https://gateway.example/v1")
    protocol: str = Field(default="openai-chat", description="API 协议，目前只有 openai-chat")
    api_key: str = Field(default="", description="API 密钥；PATCH 时留空表示不改")
    models: list[str] = Field(default_factory=list, description="模型 id 列表")


class ProviderPatch(BaseModel):
    """PATCH 请求体：所有字段可选，只改传了的。"""

    label: str | None = None
    base_url: str | None = None
    protocol: str | None = None
    api_key: str | None = None
    models: list[str] | None = None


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
    """内置 + 自定义的模型清单。

    内置那一条来自 `.env`（`LLM_MODEL`），补上 `deepseek/` 前缀 —— 与
    `LLMClient.from_env()` 的补前缀逻辑一致，否则界面显示的名字和实际发出去的对不上。
    """
    settings = get_settings()
    raw = settings.llm_model
    builtin_model = raw if "/" in raw else f"deepseek/{raw}"
    entries = [ModelEntry(id=builtin_model, owned_by="env", priced=is_priced(builtin_model))]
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
        summary="可用模型列表（内置 + 自定义）",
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
        )
        _validate(merged)
        store.upsert(merged)
        get_client.cache_clear()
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
        if not store.delete(provider_id):
            raise ProviderNotFoundError(f"provider 不存在: {provider_id}")
        get_client.cache_clear()
        return {"deleted": provider_id}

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
        url = f"{config.base_url.rstrip('/')}/models"
        headers = {"Authorization": f"Bearer {config.api_key or 'not-required'}"}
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


__all__ = [
    "DiscoverResponse",
    "ModelEntry",
    "ModelListResponse",
    "ProviderConflictError",
    "ProviderIn",
    "ProviderInputError",
    "ProviderNotFoundError",
    "ProviderPatch",
    "register_provider_routes",
]

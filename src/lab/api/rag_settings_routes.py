"""设置页「向量与精排」端点（`/admin/settings/rag`）。
写 `data/rag.json` 后必须 `get_embedder.cache_clear()`；索引状态查库失败归一成 `unknown`。
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

import httpx
from fastapi import Depends, FastAPI, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from lab.api.auth import require_token
from lab.api.provider_routes import DiscoverResponse
from lab.api.rag_deps import get_embedder
from lab.core.config import Settings, get_settings
from lab.core.errors import InvalidRagSettings, RagSettingsUnavailable
from lab.db.models import Document
from lab.db.session import get_sessionmaker
from lab.rag_settings import (
    RagOverrides,
    clear,
    effective_settings,
    load,
    overridden_fields,
    set_fields,
)

logger = logging.getLogger(__name__)

#: 与 `provider_routes._DISCOVER_TIMEOUT_S` 同值；各写一份避免跨模块耦合。
_DISCOVER_TIMEOUT_S = 10.0

#: 一次最多回 200 个模型名：前端下拉框装不下更多。
MAX_DISCOVERED_MODELS = 200

#: 允许的 provider 取值；发现端点只区 `api` / `local`（`hash` 没有上游）。
_DISCOVERABLE_PROVIDERS = ("api", "local")

RagIndexState = Literal["fresh", "stale", "unknown"]


class RagIndexStatus(BaseModel):
    """库里的向量和当前 embedder 是否对得上。"""

    state: RagIndexState
    #: 库里出现过的 embedding 模型名（去重）；`unknown` 时是空列表。
    models: list[str] = Field(default_factory=list)
    #: 已入库文档数。`unknown` 时是 0（同上）。
    documents: int = 0


class RagSettingsResponse(BaseModel):
    embedding_provider: str
    embedding_model: str
    dim: int
    rerank_provider: str
    rerank_model: str
    rerank_candidates: int
    rerank_enabled: bool
    #: `data/rag.json` 覆盖了哪些字段（界面据此标「来自运行期设置」）。
    overridden: list[str] = Field(default_factory=list)
    index: RagIndexStatus


class RagSettingsInput(BaseModel):
    """`PUT` 请求体：缺省 = 不改，显式 `null` = 清掉覆盖回落 `.env`（靠 `model_fields_set` 区分）。"""

    embedding_provider: str | None = None
    embedding_model: str | None = None
    rerank_provider: str | None = None
    rerank_model: str | None = None
    rerank_candidates: int | None = None
    rerank_enabled: bool | None = None


class DiscoverBody(BaseModel):
    """发现模型的请求体：只需要一个 provider 名。"""

    provider: Annotated[str, Field(min_length=1, max_length=32)]


async def _index_status(current_model: str) -> RagIndexStatus:
    """查库核对向量来源；任何连库失败都归一成 `unknown`，不抛。"""
    try:
        factory = get_sessionmaker()
        async with factory() as session:
            # 只取 meta 这一列：JSONB 里就剩几十字节，换来「一次查询、一个假替身就能测完」。
            metas = list((await session.execute(select(Document.meta))).scalars().all())
    except Exception as exc:  # noqa: BLE001 - 见 docstring：任何连库失败都是「核对不了」
        logger.debug("核对索引状态时连不上数据库，按 unknown 处理：%s", exc)
        return RagIndexStatus(state="unknown")

    documents = len(metas)
    if documents == 0:
        # 空库：没有历史向量，当前模型落地就是一致的。
        return RagIndexStatus(state="fresh")

    models: list[str] = []
    for meta in metas:
        if not isinstance(meta, dict):
            continue
        embedding = meta.get("embedding")
        if not isinstance(embedding, dict):
            continue
        model = embedding.get("model")
        if isinstance(model, str) and model and model not in models:
            models.append(model)
    models.sort()

    if len(models) == 1 and models[0] == current_model:
        return RagIndexStatus(state="fresh", models=models, documents=documents)
    return RagIndexStatus(state="stale", models=models, documents=documents)


def _effective_rerank_model(settings: Settings) -> str:
    """当前 provider 下**真正会被调用**的重排模型名（与 embedder 的读法同理）。"""
    if settings.rerank_provider == "local":
        return settings.local_rerank_model
    return settings.rerank_model


async def _response() -> RagSettingsResponse:
    """按「当前生效设置 + 当前 embedder」拼响应。读写端点共用。"""
    settings = effective_settings(get_settings())
    # 从 embedder 对象读 provider/model/dim：这才是真正在跑的东西。
    embedder = get_embedder()
    overrides: RagOverrides = load()
    return RagSettingsResponse(
        embedding_provider=embedder.provider,
        embedding_model=embedder.model,
        dim=embedder.dim,
        rerank_provider=settings.rerank_provider,
        rerank_model=_effective_rerank_model(settings),
        rerank_candidates=settings.rerank_candidates,
        rerank_enabled=settings.rerank_enabled,
        overridden=overridden_fields(overrides),
        index=await _index_status(embedder.model),
    )


def _apply_fields(body: RagSettingsInput) -> None:
    """把请求体翻译成 `set_fields(**...)`，**只带 `model_fields_set` 里的键**。"""
    given = body.model_fields_set
    fields: dict[str, Any] = {}
    for name in (
        "embedding_provider",
        "embedding_model",
        "rerank_provider",
        "rerank_model",
        "rerank_candidates",
        "rerank_enabled",
    ):
        if name in given:
            fields[name] = getattr(body, name)
    if fields:
        set_fields(**fields)


def register_rag_settings_routes(app: FastAPI) -> None:
    """挂四个端点。全部要求 `X-API-Token`（与其它 `/admin` 端点一致）。"""

    @app.get(
        "/admin/settings/rag",
        response_model=RagSettingsResponse,
        tags=["settings"],
        summary="读取「向量与精排」设置（含索引是否对得上）",
        dependencies=[Depends(require_token)],
    )
    async def read_rag_settings() -> RagSettingsResponse:
        """返回生效值、覆盖字段清单，以及库里的向量与当前模型是否一致；索引状态不会让请求失败。"""
        return await _response()

    @app.put(
        "/admin/settings/rag",
        response_model=RagSettingsResponse,
        tags=["settings"],
        summary="写入「向量与精排」设置（null = 清掉该条覆盖，缺省 = 不改）",
        dependencies=[Depends(require_token)],
    )
    async def write_rag_settings(body: RagSettingsInput) -> RagSettingsResponse:
        """局部更新覆盖文件；`embedding_dim` 改不了（迁移写死 `vector(1024)`，只回显实际维度）。"""
        try:
            _apply_fields(body)
        except OSError as exc:
            # 覆盖文件写不进去（权限/磁盘满）：环境问题，503 比 500 准确。
            raise RagSettingsUnavailable(
                "写入「向量与精排」覆盖文件失败",
                detail=f"{type(exc).__name__}: {exc}",
            ) from exc
        # 改了配置就必须让缓存里的 embedder 退休，否则「改了没生效」。
        get_embedder.cache_clear()
        return await _response()

    @app.delete(
        "/admin/settings/rag",
        response_model=RagSettingsResponse,
        status_code=status.HTTP_200_OK,
        tags=["settings"],
        summary="清空「向量与精排」的全部覆盖（回落到 .env）",
        dependencies=[Depends(require_token)],
    )
    async def clear_rag_settings() -> RagSettingsResponse:
        """删掉整份覆盖文件，全部回落到 `.env`。"""
        try:
            clear()
        except OSError as exc:
            raise RagSettingsUnavailable(
                "删除「向量与精排」覆盖文件失败",
                detail=f"{type(exc).__name__}: {exc}",
            ) from exc
        get_embedder.cache_clear()
        return await _response()

    @app.post(
        "/admin/settings/rag/models:discover",
        response_model=DiscoverResponse,
        tags=["settings"],
        summary="向当前 provider 的 /models 拉一次可用模型",
        dependencies=[Depends(require_token)],
    )
    def discover_rag_models(body: DiscoverBody) -> DiscoverResponse:
        """代理 `GET {base_url}/models` 供设置页下拉框；用 POST 因为有外部副作用且不应被缓存。

        失败返回 `{"models": [], "error": "..."}`，让界面允许手工填模型名。
        """
        if body.provider not in _DISCOVERABLE_PROVIDERS:
            raise InvalidRagSettings(
                f"provider 只能是 {' / '.join(_DISCOVERABLE_PROVIDERS)}，收到 {body.provider!r}",
                detail="hash 走的是本地确定性向量，没有上游 /models 可发现",
            )
        settings = effective_settings(get_settings())
        if body.provider == "local":
            base_url = settings.local_base_url
            api_key: str | None = None
        else:
            base_url = settings.embedding_api_base
            secret = settings.embedding_api_key
            api_key = secret.get_secret_value() if secret is not None else None
        url = f"{base_url.rstrip('/')}/models"
        headers = {"Authorization": f"Bearer {api_key or 'not-required'}"}
        try:
            # trust_env=False：WSL 里 http_proxy 会把发往 127.0.0.1:1234 的请求也劫走。
            with httpx.Client(timeout=_DISCOVER_TIMEOUT_S, trust_env=False) as client:
                response = client.get(url, headers=headers)
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPStatusError as exc:
            return DiscoverResponse(error=f"上游返回 {exc.response.status_code}")
        except httpx.HTTPError as exc:
            return DiscoverResponse(error=f"连不上该地址: {exc.__class__.__name__}")
        except ValueError:
            return DiscoverResponse(error="上游返回的不是 JSON")
        raw_items = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(raw_items, list):
            return DiscoverResponse(error="上游 /models 响应里没有 data 数组")
        models = [
            item["id"]
            for item in raw_items
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        ]
        return DiscoverResponse(models=models[:MAX_DISCOVERED_MODELS])


__all__ = [
    "MAX_DISCOVERED_MODELS",
    "DiscoverBody",
    "RagIndexState",
    "RagIndexStatus",
    "RagSettingsInput",
    "RagSettingsResponse",
    "register_rag_settings_routes",
]

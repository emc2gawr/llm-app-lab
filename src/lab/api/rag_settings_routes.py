"""设置页「向量与精排」端点（`/admin/settings/rag`）。
写 `data/rag.json` 后必须 `get_embedder.cache_clear()`；索引状态查库失败归一成 `unknown`。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated, Any, Literal

import httpx
from fastapi import Depends, FastAPI, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from lab.api.auth import require_token
from lab.api.provider_routes import DiscoverResponse
from lab.api.rag_deps import get_embedder
from lab.api.rag_reindex_job import ReindexJob, get_reindex_job
from lab.core.config import Settings, get_settings
from lab.core.errors import InvalidRagSettings, RagSettingsUnavailable, ReindexConflict
from lab.db.models import Document
from lab.db.session import get_sessionmaker
from lab.rag.embedding.base import EmbeddingIdentity, embedding_meta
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

#: 允许的 provider 取值；发现端点只区 `api` / `local`（`hash` 没有上游），`any` 两个都问。
_DISCOVERABLE_PROVIDERS = ("api", "local", "any")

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


async def _index_status(space: EmbeddingIdentity) -> RagIndexStatus:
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

    models: set[str] = set()
    matched = 0
    for meta in metas:
        if not isinstance(meta, dict):
            continue
        embedding = meta.get("embedding")
        if not isinstance(embedding, dict):
            continue
        model = embedding.get("model")
        if isinstance(model, str) and model:
            models.add(model)
        if all(embedding.get(key) == value for key, value in space.items()):
            matched += 1

    state: Literal["fresh", "stale"] = "fresh" if matched == documents else "stale"
    return RagIndexStatus(state=state, models=sorted(models), documents=documents)


def _effective_rerank_model(settings: Settings) -> str:
    """当前 provider 下**真正会被调用**的重排模型名（与 embedder 的读法同理）。"""
    if settings.rerank_provider == "local":
        return settings.local_rerank_model
    return settings.rerank_model


def _endpoint_for(settings: Settings, provider: str) -> tuple[str, str | None]:
    """`(base_url, api_key)`：`local` 不需要 key，`api` 用 DashScope 的。"""
    if provider == "local":
        return settings.local_base_url, None
    secret = settings.embedding_api_key
    return settings.embedding_api_base, secret.get_secret_value() if secret is not None else None


def _models_at(settings: Settings, provider: str) -> tuple[list[str], str | None]:
    """向某个服务的 `/models` 拉一次模型名；失败返回 `([], 原因)`，不抛。"""
    base_url, api_key = _endpoint_for(settings, provider)
    url = f"{base_url.rstrip('/')}/models"
    headers = {"Authorization": f"Bearer {api_key or 'not-required'}"}
    try:
        # trust_env=False：WSL 里 http_proxy 会把发往 127.0.0.1:1234 的请求也劫走。
        with httpx.Client(timeout=_DISCOVER_TIMEOUT_S, trust_env=False) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPStatusError as exc:
        return [], f"上游返回 {exc.response.status_code}"
    except httpx.HTTPError as exc:
        return [], f"连不上该地址: {exc.__class__.__name__}"
    except ValueError:
        return [], "上游返回的不是 JSON"
    raw_items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(raw_items, list):
        return [], "上游 /models 响应里没有 data 数组"
    models = [
        item["id"]
        for item in raw_items
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    ]
    return models, None


def _discover(settings: Settings, provider: str) -> DiscoverResponse:
    """`api` / `local` 只问一个服务；`any` 合并两边、按首次出现去重。"""
    if provider != "any":
        models, error = _models_at(settings, provider)
        return DiscoverResponse(models=models[:MAX_DISCOVERED_MODELS], error=error)
    local_models, local_error = _models_at(settings, "local")
    api_models, api_error = _models_at(settings, "api")
    merged = list(dict.fromkeys([*local_models, *api_models]))
    if not merged:
        return DiscoverResponse(
            error=f"本地：{local_error or '没有返回模型'}；云端：{api_error or '没有返回模型'}"
        )
    return DiscoverResponse(models=merged[:MAX_DISCOVERED_MODELS])


def _resolve_provider(settings: Settings, kind: str, model: str) -> str | None:
    """按模型名反查该用哪个服务：本地优先，其次云端（`kind == "rerank"` 只认有 key 的云端）。

    查不到返回 `None`（模型可能还没加载/是新加的名字），此时保留原来的 provider。
    """
    local_models, _ = _models_at(settings, "local")
    if model in local_models:
        return "local"
    if kind == "rerank":
        return (
            "api"
            if settings.rerank_api_key is not None or settings.embedding_api_key is not None
            else None
        )
    api_models, _ = _models_at(settings, "api")
    return "api" if model in api_models else None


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
        index=await _index_status(embedding_meta(embedder)),
    )


#: 允许覆盖的字段（顺序固定，报错与落盘都好 diff）。
_FIELDS = (
    "embedding_provider",
    "embedding_model",
    "rerank_provider",
    "rerank_model",
    "rerank_candidates",
    "rerank_enabled",
)


def _fields_from(body: RagSettingsInput) -> dict[str, Any]:
    """只取 `model_fields_set` 里出现过的键：缺省 ≠ 清空。"""
    given = body.model_fields_set
    return {name: getattr(body, name) for name in _FIELDS if name in given}


async def _fill_providers(settings: Settings, fields: dict[str, Any]) -> None:
    """只给了模型名时按名字反查服务，界面上因此不需要「本地/云端」这个选项。"""
    for kind, model_field, provider_field in (
        ("embedding", "embedding_model", "embedding_provider"),
        ("rerank", "rerank_model", "rerank_provider"),
    ):
        model = fields.get(model_field)
        if not isinstance(model, str) or not model or provider_field in fields:
            continue
        resolved = await asyncio.to_thread(_resolve_provider, settings, kind, model)
        if resolved is not None:
            fields[provider_field] = resolved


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
        settings = effective_settings(get_settings())
        fields = _fields_from(body)
        await _fill_providers(settings, fields)
        try:
            if fields:
                set_fields(**fields)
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
        summary="拉一次可用模型（provider=any 时本地与云端一起）",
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
        return _discover(effective_settings(get_settings()), body.provider)


class RagReindexStatus(BaseModel):
    """重建索引的进度；`running` 时 `done/documents` 有效，`done` 时 `chunks/embedded` 是总数。"""

    state: Literal["idle", "running", "done", "failed", "cancelled"]
    documents: int = 0
    done: int = 0
    chunks: int = 0
    embedded: int = 0
    failed: list[tuple[str, str]] = Field(default_factory=list)
    error: str | None = None
    cancelling: bool = False
    started_at: str | None = None
    finished_at: str | None = None


def _reindex_response(job: ReindexJob) -> RagReindexStatus:
    snapshot = job.snapshot()
    return RagReindexStatus(
        state=snapshot.state,
        documents=snapshot.documents,
        done=snapshot.done,
        chunks=snapshot.chunks,
        embedded=snapshot.embedded,
        failed=list(snapshot.failed),
        error=snapshot.error,
        cancelling=snapshot.cancelling,
        started_at=snapshot.started_at,
        finished_at=snapshot.finished_at,
    )


def register_reindex_routes(app: FastAPI) -> None:
    """重建索引的三个端点：查进度 / 开始 / 取消。全部要求 `X-API-Token`。"""

    @app.get(
        "/admin/settings/rag/reindex",
        response_model=RagReindexStatus,
        tags=["settings"],
        summary="查询重建索引的进度",
        dependencies=[Depends(require_token)],
    )
    async def read_reindex(
        job: Annotated[ReindexJob, Depends(get_reindex_job)],
    ) -> RagReindexStatus:
        """只读；空闲时 `state == "idle"`，从不因上一次失败而报错。"""
        return _reindex_response(job)

    @app.post(
        "/admin/settings/rag/reindex",
        response_model=RagReindexStatus,
        status_code=status.HTTP_202_ACCEPTED,
        tags=["settings"],
        summary="按当前向量模型重算库里全部切片的向量",
        dependencies=[Depends(require_token)],
    )
    async def start_reindex(
        job: Annotated[ReindexJob, Depends(get_reindex_job)],
    ) -> RagReindexStatus:
        """后台任务：立即返回 `running`，进度用 GET 轮询；已在跑时 409。"""
        try:
            job.start()
        except RuntimeError as exc:
            raise ReindexConflict(str(exc)) from exc
        return _reindex_response(job)

    @app.post(
        "/admin/settings/rag/reindex/cancel",
        response_model=RagReindexStatus,
        status_code=status.HTTP_202_ACCEPTED,
        tags=["settings"],
        summary="停止正在进行的重建（在文档边界退出）",
        dependencies=[Depends(require_token)],
    )
    async def cancel_reindex(
        job: Annotated[ReindexJob, Depends(get_reindex_job)],
    ) -> RagReindexStatus:
        """返回的 `cancelling` 为 true：任务还没停，但下一个文档前会退出。"""
        try:
            job.cancel()
        except RuntimeError as exc:
            raise ReindexConflict(str(exc)) from exc
        return _reindex_response(job)


__all__ = [
    "MAX_DISCOVERED_MODELS",
    "DiscoverBody",
    "RagIndexState",
    "RagIndexStatus",
    "RagReindexStatus",
    "RagSettingsInput",
    "RagSettingsResponse",
    "register_rag_settings_routes",
    "register_reindex_routes",
]

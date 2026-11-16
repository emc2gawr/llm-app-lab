"""W8-B3：设置页里「向量与精排」的四个端点。

契约在 `web/src/lib/api.ts`（`RagSettingsResponse` / `RagSettingsInput`），
持久化在 `lab.rag_settings`（`data/rag.json`）。这里只做三件事：

1. **回显**：`GET` 把「`.env` + 覆盖」的合成结果和**当前 embedder 真实在用的**
   provider/model 一起返回，再顺手核对一次库里的向量是否还对得上；
2. **改写**：`PUT` / `DELETE` 落盘后**必须清 embedder 缓存**（见下）；
3. **发现**：`models:discover` 用当前生效的地址去问上游有哪些模型可选。

为什么 `GET` 的 `embedding_model` 取自 embedder 对象而不是 `settings`：
`EMBEDDING_PROVIDER=local` 时真正干活的是 `local_embedding_model`，而
`settings.embedding_model` 仍然是 DashScope 的默认值 —— 照配置回显会让界面长期
显示一个从没被调用过的名字（`lab.rag.embedding.base.Embedder.model` 的注释写了
这次踩坑的经过）。`GET /v1/index-info` 已经是这个读法，这里保持一致。

为什么写完之后要 `get_embedder.cache_clear()`：`get_embedder` 是
`@lru_cache(maxsize=1)`（embedder 里有 httpx 连接池，不能每请求造一个），它**不会**
自己发现 `data/rag.json` 变了。不清就是「界面里改了模型，检索还是用旧模型」，
而且不报错，只能重启进程 —— 与 `provider_routes` 写完 provider 后清 `get_client`
缓存是同一类问题。rerank 侧不需要清：`_make_client` 每次调用都新建客户端。

为什么索引状态查询抓住所有异常：这个端点要在**没有任何数据库**的机器上也能
打开设置页。没有 postgres 时「核对不了」是正确结论，不是错误 —— 返回
`index.state = "unknown"`，界面显示「无法核对」。让它 500 等于把设置页一起
做掉了，用户连改模型的机会都没有。

**维度不在这里改**：`chunks.embedding` 是迁移里写死的 `vector(1024)`。响应里的
`dim` 永远来自 embedder（= 实际列维度），请求体里根本没有这个字段。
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

#: 与 `provider_routes._DISCOVER_TIMEOUT_S` 同值。刻意各写一份：那是 provider
#: 端点自己的常量，跨模块 import 会让「改一处影响两处」；而这两个端点的取舍
#: 完全一样（上游可能是本机 LM Studio，也可能是公网网关，10s 够慢机器起来）。
_DISCOVER_TIMEOUT_S = 10.0

#: 一次最多回 200 个模型名：`providers.store.MAX_MODELS` 也是 200，前端下拉框
#: 装不下更多，超出的部分是噪声。
MAX_DISCOVERED_MODELS = 200

#: 允许的 provider 取值。和 `lab.rag_settings.EMBEDDING_PROVIDERS` 一致，
#: 但发现端点只区 `api` / `local` 两类（`hash` 没有上游，无从发现）。
_DISCOVERABLE_PROVIDERS = ("api", "local")

RagIndexState = Literal["fresh", "stale", "unknown"]


class RagIndexStatus(BaseModel):
    """库里的向量和当前 embedder 是否对得上。"""

    state: RagIndexState
    #: 库里出现过的 embedding 模型名（去重）。`unknown` 时是空列表 —— 没连上库
    #: 就是不知道，不编。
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
    """`PUT` 的请求体。

    **字段缺省 = 不改**；**显式 `null` = 清掉这条覆盖、回落到 `.env`**。
    两者的区别靠 `model_fields_set` 判断 —— 不能只看值是不是 None，否则
    「只想改精排开关」的请求会把 embedding 的覆盖一起清掉。
    """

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
    """查库核对「库里的向量是谁产的」。**任何连库失败都归一成 `unknown`，不抛。**

    异常类型太多（`OperationalError` / `psycopg.OperationalError` /
    `InterfaceError` / 干脆 `OSError`），对用户来说都是同一件事：「没连上数据库，
    核对不了」。所以这里 `except Exception`，只 `logger.debug` 记一笔 ——
    `debug` 不是 `warning`：没有 postgres 是这个项目的**正常**开发状态
    （见 `tests/conftest.py` 与 README），用 warning 会把日志刷满。

    取数据的方式是 `select(Document.meta)` 而不是在 SQL 里抠 `meta->'embedding'`：
    后者要 `JSONB` 的方言运算符，会把这条查询绑死在 Postgres 上，而单测里
    这个函数是唯一「真会碰库」的地方 —— 让它在别的方言下也能跑完更省事。
    """
    try:
        factory = get_sessionmaker()
        async with factory() as session:
            # 只取 meta 这一列：JSONB 里就剩几十字节，一次扫全表也扛得住，
            # 换来的是「一次查询、一个假替身就能测完」。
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
        """返回当前生效值、覆盖字段清单，以及库里的向量与当前模型是否一致。

        索引状态**永远不会**让这个请求失败：连不上库时是 `unknown`
        （「核对不了」），不是 500 —— 没有 postgres 的机器也必须能打开设置页。
        """
        return await _response()

    @app.put(
        "/admin/settings/rag",
        response_model=RagSettingsResponse,
        tags=["settings"],
        summary="写入「向量与精排」设置（null = 清掉该条覆盖，缺省 = 不改）",
        dependencies=[Depends(require_token)],
    )
    async def write_rag_settings(body: RagSettingsInput) -> RagSettingsResponse:
        """局部更新覆盖文件。

        `embedding_dim` **改不了**：它是数据库迁移里写死的 `vector(1024)`，
        改配置只会让 INSERT 在很远的地方炸。响应里的 `dim` 永远来自 embedder
        （= 实际列维度），界面照它显示即可。手写在 `data/rag.json` 里的
        `embedding_dim` 会被忽略（见 `lab.rag_settings.IGNORED_FIELDS`）。

        非法取值由 `lab.rag_settings` 抛 `InvalidRagSettings`（→ 422），
        写不进去是 `RagSettingsUnavailable`（→ 503）。
        """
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
        """代理 `GET {base_url}/models`，用于设置页的模型下拉框。

        写成 POST 的理由与 `provider_routes` 的 discover 一致：它对外部世界可能
        有副作用（消耗一次上游配额），响应也不该被中间层缓存。

        失败不抛：`{"models": [], "error": "..."}` 让界面显示一行提示并允许
        手工填模型名。真正 500 的只有我们自己的 bug。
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
            # trust_env=False：WSL 里 http_proxy=127.0.0.1:7897 会把发往
            # 127.0.0.1:1234 的请求也劫走（见 src/lab/rag/embedding/local.py
            # 模块 docstring 第 4 条）。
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

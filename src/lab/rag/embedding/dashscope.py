"""D5：通义 `text-embedding-v3`（DashScope 的 OpenAI 兼容接口）。

三个必须自己处理的点，每个都在真机上踩过或者会踩：

1. **单批最多 10 条**（`EMBEDDING_BATCH_SIZE` 的上界就是它）。超了服务端直接
   `InvalidParameter`，不会"自动帮你截断"，所以分批是我们的事。
2. **重试只对"可能会好"的错误**：429（限流）、5xx、超时/连接错误值得退避重试；
   401（key 错）、400（请求体错）重试一百次也是错的，只会把账单翻倍、把问题掩盖得更久。
3. **响应顺序不保证**：OpenAI 兼容接口的 `data[]` 带 `index`，必须按它还原顺序，
   否则第 3 段文本拿到第 7 段的向量 —— 这种错误不会报错，只会让检索结果莫名其妙。

维度也要校验：服务端返回 768 维而表里是 `vector(1024)` 时，`INSERT` 会失败在
数据库层，报错信息离现场很远（`expected 1024 dimensions, not 768`）。在解析响应时就拦下，
错误信息里直接带上"配置的 dim 是多少、服务端给了多少"。
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import httpx
from pydantic import SecretStr

from lab.core.config import Settings
from lab.rag.embedding.base import Embedder
from lab.rag.errors import EmbeddingError, EmbeddingNotConfiguredError

#: 值得重试的状态码。408/425/429 是"现在不行，等会儿可能行"；5xx 是服务端抖动。
_RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
#: DashScope text-embedding-v3 的硬上限，和 `Settings.embedding_batch_size` 的 `le=10` 对齐。
_MAX_BATCH = 10


class _Retryable(Exception):
    """内部信号：这个错误值得再试一次。不对外暴露。"""


class DashScopeEmbedder:
    """批量 embedding 客户端。

    `sleep` 可注入：测试里传一个记录调用的假 sleep，就不用真的等退避
    （否则"重试 4 次"的用例要跑 3.5 秒，还会让 CI 变慢、变脆）。
    """

    def __init__(
        self,
        *,
        api_key: SecretStr | str | None,
        base_url: str,
        model: str,
        dim: int,
        batch_size: int = _MAX_BATCH,
        timeout_s: float = 30.0,
        connect_timeout_s: float = 5.0,
        max_attempts: int = 4,
        backoff_s: float = 0.5,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not 1 <= batch_size <= _MAX_BATCH:
            raise ValueError(f"batch_size 必须在 1..{_MAX_BATCH} 之间，收到 {batch_size}")
        if dim <= 0:
            raise ValueError(f"dim 必须为正数，收到 {dim}")
        if max_attempts <= 0:
            raise ValueError(f"max_attempts 必须为正数，收到 {max_attempts}")

        if isinstance(api_key, SecretStr):
            api_key = api_key.get_secret_value()
        self._api_key: str | None = api_key or None
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._dim = dim
        self._batch_size = batch_size
        self._timeout = httpx.Timeout(timeout_s, connect=connect_timeout_s)
        self._max_attempts = max_attempts
        self._backoff_s = backoff_s
        self._sleep: Callable[[float], Awaitable[None]] = sleep or asyncio.sleep
        self._transport = transport
        self._api_calls = 0

    # ------------------------------------------------------------------
    # Embedder 协议
    # ------------------------------------------------------------------
    @property
    def dim(self) -> int:
        return self._dim

    @property
    def model(self) -> str:
        return self._model

    @property
    def provider(self) -> str:
        return "api"

    @property
    def api_calls(self) -> int:
        return self._api_calls

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """分批 + 重试，返回与 `texts` 同序的向量。"""
        if not texts:
            return []
        if self._api_key is None:
            raise EmbeddingNotConfiguredError(
                "没有配置 EMBEDDING_API_KEY，无法调用 embedding 服务",
                detail=(
                    "解析/清洗/切片（D2~D4）不需要 key；要真正向量化，"
                    "请在 .env 里配 EMBEDDING_API_KEY，或改用 --embedder hash 跑离线链路"
                ),
            )

        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            vectors.extend(await self._embed_batch(batch))
        return vectors

    @classmethod
    def from_settings(cls, settings: Settings) -> DashScopeEmbedder:
        """按 `.env` 构造。`EMBEDDING_PROVIDER=none/local` 时由调用方决定怎么处理。"""
        return cls(
            api_key=settings.embedding_api_key,
            base_url=settings.embedding_api_base,
            model=settings.embedding_model,
            dim=settings.embedding_dim,
            batch_size=settings.embedding_batch_size,
            timeout_s=settings.read_timeout_s or settings.timeout_s,
            connect_timeout_s=settings.connect_timeout_s,
        )

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    async def _embed_batch(self, batch: Sequence[str]) -> list[list[float]]:
        last: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                return await self._post(batch)
            except _Retryable as exc:
                last = exc
                if attempt >= self._max_attempts:
                    break
                # 指数退避 + 抖动：并发重试的客户端不会在同一毫秒一起回来。
                delay = self._backoff_s * (2 ** (attempt - 1))
                await self._sleep(delay + random.uniform(0, delay / 2))
        raise EmbeddingError(
            f"embedding 请求重试 {self._max_attempts} 次仍失败",
            detail=str(last),
        )

    async def _post(self, batch: Sequence[str]) -> list[list[float]]:
        url = f"{self._base_url}/embeddings"
        payload: dict[str, Any] = {
            "model": self._model,
            "input": list(batch),
            "dimensions": self._dim,
            "encoding_format": "float",
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        self._api_calls += 1
        try:
            async with httpx.AsyncClient(
                transport=self._transport, timeout=self._timeout
            ) as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            # 连接失败 / 读超时：值得重试（服务端可能只是抖了一下）。
            raise _Retryable(f"{type(exc).__name__}: {exc}") from exc

        if response.status_code in _RETRYABLE_STATUS:
            raise _Retryable(f"HTTP {response.status_code}: {response.text[:200]}")
        if response.status_code >= 400:
            # 401/400 这类重试无意义，直接失败，把服务端的原话带出去。
            raise EmbeddingError(
                f"embedding 服务返回 HTTP {response.status_code}",
                detail=response.text[:500],
            )
        return self._parse(response, expected=len(batch))

    def _parse(self, response: httpx.Response, *, expected: int) -> list[list[float]]:
        try:
            payload: object = response.json()
        except ValueError as exc:
            raise EmbeddingError(
                "embedding 服务返回的不是 JSON", detail=response.text[:300]
            ) from exc
        if not isinstance(payload, dict):
            raise EmbeddingError("embedding 响应不是对象", detail=str(payload)[:300])

        data = payload.get("data")
        if not isinstance(data, list):
            raise EmbeddingError("embedding 响应缺少 data 数组", detail=str(payload)[:300])
        if len(data) != expected:
            raise EmbeddingError(
                f"embedding 返回了 {len(data)} 条，期望 {expected} 条",
                detail="条数对不上说明请求被服务端截断或改写，继续用会错位",
            )

        ordered: list[list[float] | None] = [None] * expected
        for item in data:
            if not isinstance(item, dict):
                raise EmbeddingError("embedding 的 data 元素不是对象", detail=str(item)[:200])
            index = item.get("index")
            embedding = item.get("embedding")
            if not isinstance(index, int) or not 0 <= index < expected:
                raise EmbeddingError(f"embedding 的 index 非法：{index!r}")
            if not isinstance(embedding, list):
                raise EmbeddingError(f"第 {index} 条 embedding 不是数组")
            vector = [float(value) for value in embedding]
            if len(vector) != self._dim:
                raise EmbeddingError(
                    f"维度不一致：配置 dim={self._dim}，服务端返回 {len(vector)}",
                    detail=(
                        "表结构是 vector(EMBEDDING_DIM)，配置里是 EMBEDDING_DIM，两者必须一致；"
                        "换模型/换维度要新增迁移并重灌全部向量"
                    ),
                )
            ordered[index] = vector

        missing = [i for i, vector in enumerate(ordered) if vector is None]
        if missing:
            raise EmbeddingError(f"embedding 响应缺少索引：{missing[:5]}")
        return [vector for vector in ordered if vector is not None]


def make_embedder(settings: Settings, *, kind: str | None = None) -> Embedder:
    """按 `kind` 造一个 embedder；`kind=None` 时用 `Settings.embedding_provider`。

    `kind="hash"` 是**离线确定性**实现（见 `hash.py`），只用来在没有 key 的环境里
    验证"入库 + 检索"链路；它产出的向量没有语义，不能用来评估检索质量。

    为什么默认值走 settings 而不是写死 `"api"`：D6 的 HTTP 端点也要造 embedder，
    若它写死 `"api"`，`EMBEDDING_PROVIDER=hash` 就只对命令行脚本生效，
    接口冒烟在无 key 的环境里根本跑不起来。
    """
    resolved = settings.embedding_provider if kind is None else kind
    if resolved == "api":
        return DashScopeEmbedder.from_settings(settings)
    if resolved == "local":
        # 延迟导入：只有真的用本地方案时才加载 httpx 客户端与配置读取，
        # 也让"本地方案"与"云端方案"在依赖上互不影响。
        from lab.rag.embedding.local import LocalEmbedder

        return LocalEmbedder.from_settings(settings)
    if resolved == "hash":
        from lab.rag.embedding.hash import HashEmbedder

        return HashEmbedder(dim=settings.embedding_dim)
    raise ValueError(f"未知的 embedder 类型：{resolved!r}（可选 api / local / hash）")

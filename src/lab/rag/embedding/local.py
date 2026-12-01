"""LM Studio 本地 embedding（OpenAI 兼容 `/v1/embeddings`）。
与 `DashScopeEmbedder` 的差别：不需要 key（`Authorization` 可选）；不传 `dimensions`（LM Studio 会忽略它，
维度一致性改由客户端校验兜底）；批次可以更大（默认 16，不是服务端限制）；必须 `trust_env=False`，
否则 `http_proxy` 会把发往 127.0.0.1 的请求也塞给代理。
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import httpx
from pydantic import SecretStr

from lab.core.config import Settings
from lab.rag.errors import EmbeddingError

#: 值得重试的状态码。本地服务不限额，但模型加载 / 显存抖动仍会 5xx，重试有意义。
_RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})

#: 本地服务的默认批次。不是服务端限制，是"一次塞太多会让首 token 变慢"的折中。
_DEFAULT_BATCH = 16


class _Retryable(Exception):
    """内部信号：这个错误值得再试一次。"""


class LocalEmbedder:
    """LM Studio（或任何 OpenAI 兼容服务）的批量 embedding 客户端。

    `sleep` 可注入：测试传假 sleep 就不必真的等退避。
    """

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        dim: int,
        api_key: SecretStr | str | None = None,
        batch_size: int = _DEFAULT_BATCH,
        timeout_s: float = 120.0,
        connect_timeout_s: float = 5.0,
        max_attempts: int = 3,
        backoff_s: float = 0.5,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if batch_size <= 0:
            raise ValueError(f"batch_size 必须为正数，收到 {batch_size}")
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
        # 本地首次调用要加载模型进显存，给比 DashScope 宽松得多的读超时。
        self._timeout = httpx.Timeout(timeout_s, connect=connect_timeout_s)
        self._max_attempts = max_attempts
        self._backoff_s = backoff_s
        self._sleep: Callable[[float], Awaitable[None]] = sleep or asyncio.sleep
        self._transport = transport
        self._api_calls = 0

    @property
    def dim(self) -> int:
        return self._dim

    @property
    def model(self) -> str:
        return self._model

    @property
    def provider(self) -> str:
        return "local"

    @property
    def api_calls(self) -> int:
        return self._api_calls

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """分批 + 重试，返回与 `texts` 同序的向量。"""
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            vectors.extend(await self._embed_batch(batch))
        return vectors

    @classmethod
    def from_settings(cls, settings: Settings) -> LocalEmbedder:
        """按 `.env` 构造（`EMBEDDING_PROVIDER=local` 时由 `make_embedder` 调）。"""
        return cls(
            base_url=settings.local_base_url,
            model=settings.local_embedding_model,
            dim=settings.embedding_dim,
            batch_size=settings.local_embedding_batch_size,
            timeout_s=settings.read_timeout_s or settings.timeout_s,
            connect_timeout_s=settings.connect_timeout_s,
        )

    async def _embed_batch(self, batch: Sequence[str]) -> list[list[float]]:
        last: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                return await self._post(batch)
            except _Retryable as exc:
                last = exc
                if attempt >= self._max_attempts:
                    break
                delay = self._backoff_s * (2 ** (attempt - 1))
                await self._sleep(delay + random.uniform(0, delay / 2))
        raise EmbeddingError(
            f"本地 embedding 请求重试 {self._max_attempts} 次仍失败",
            detail=str(last),
        )

    async def _post(self, batch: Sequence[str]) -> list[list[float]]:
        url = f"{self._base_url}/embeddings"
        payload: dict[str, Any] = {
            "model": self._model,
            "input": list(batch),
            "encoding_format": "float",
        }
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"
        self._api_calls += 1
        try:
            # trust_env=False：否则 http_proxy 会把发往 127.0.0.1 的请求也塞给代理。
            async with httpx.AsyncClient(
                transport=self._transport, timeout=self._timeout, trust_env=False
            ) as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise _Retryable(f"{type(exc).__name__}: {exc}") from exc

        if response.status_code in _RETRYABLE_STATUS:
            raise _Retryable(f"HTTP {response.status_code}: {response.text[:200]}")
        if response.status_code >= 400:
            raise EmbeddingError(
                f"本地 embedding 服务返回 HTTP {response.status_code}",
                detail=(
                    f"{response.text[:300]}｜检查 LOCAL_BASE_URL={self._base_url} "
                    f"是否指向 LM Studio 的 Local Server（默认 http://127.0.0.1:1234/v1），"
                    f"以及模型 {self._model!r} 是否已加载"
                ),
            )
        return self._parse(response, expected=len(batch))

    def _parse(self, response: httpx.Response, *, expected: int) -> list[list[float]]:
        try:
            payload: object = response.json()
        except ValueError as exc:
            raise EmbeddingError(
                "本地 embedding 服务返回的不是 JSON", detail=response.text[:300]
            ) from exc
        if not isinstance(payload, dict):
            raise EmbeddingError("本地 embedding 响应不是对象", detail=str(payload)[:300])

        data = payload.get("data")
        if not isinstance(data, list):
            raise EmbeddingError("本地 embedding 响应缺少 data 数组", detail=str(payload)[:300])
        if len(data) != expected:
            raise EmbeddingError(
                f"本地 embedding 返回了 {len(data)} 条，期望 {expected} 条",
                detail="条数对不上说明请求被服务端截断或改写，继续用会错位",
            )

        ordered: list[list[float] | None] = [None] * expected
        for item in data:
            if not isinstance(item, dict):
                raise EmbeddingError("本地 embedding 的 data 元素不是对象", detail=str(item)[:200])
            index = item.get("index")
            embedding = item.get("embedding")
            if not isinstance(index, int) or not 0 <= index < expected:
                raise EmbeddingError(f"本地 embedding 的 index 非法：{index!r}")
            if not isinstance(embedding, list):
                raise EmbeddingError(f"第 {index} 条 embedding 不是数组")
            vector = [float(value) for value in embedding]
            if len(vector) != self._dim:
                raise EmbeddingError(
                    f"维度不一致：配置 EMBEDDING_DIM={self._dim}，本地服务返回 {len(vector)}",
                    detail=(
                        "表结构是 vector(EMBEDDING_DIM)，两者必须一致。"
                        "换成本地模型时若维度不同，要么改 EMBEDDING_DIM 并新增迁移 + 重灌全部向量，"
                        "要么换一个输出维度匹配的模型"
                    ),
                )
            ordered[index] = vector

        missing = [i for i, vector in enumerate(ordered) if vector is None]
        if missing:
            raise EmbeddingError(f"本地 embedding 响应缺少索引：{missing[:5]}")
        return [vector for vector in ordered if vector is not None]


__all__ = ["LocalEmbedder"]

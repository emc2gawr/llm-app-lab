"""W5-D3：DashScope `qwen3-rerank` 客户端（只做"重排"，不接入检索链路）。

为什么 W5-M2 就写它：M3 要拿它做"初召回 20 → 重排 → 3~5"的实验，而实验的
价值在于**数字可比**（同一批候选、同一把尺子）。客户端先写好并单独跑通，
M3 就只改链路、不改基础设施。

两个必须记住的事实（都来自实测，写进 `docs/decisions-w5.md` D3）：

1. `gte-rerank-v2` 官方公告 2026-05-30 下线，别再用；`qwen3-rerank` 实测
   5 条候选 148ms / 204 tokens，区分度正常。
2. **`relevance_score` 是"本次请求内的相对分数"，跨请求不可比** —— 所以它
   不能当拒答阈值用。拒答走向量余弦距离（绝对量），rerank 只负责"在这批候选
   里谁更相关"。
"""

from __future__ import annotations

from collections.abc import Sequence

import httpx

from lab.core.config import Settings, get_settings
from lab.rag.errors import RerankError, RerankNotConfiguredError

#: DashScope 的重排端点（不是 OpenAI 兼容格式，路径按官方文档拼）。
_ENDPOINT = "/text-rerank/text-rerank"

#: 单请求最多多少条候选（服务端硬限制）。
MAX_CANDIDATES = 500

#: 单条文档的建议上限（token），服务端超了会报错；调用方自己控长度。
MAX_DOCUMENT_TOKENS = 4000

DEFAULT_MODEL = "qwen3-rerank"


def rerank_url(base_url: str) -> str:
    """把配置里的 base 拼成完整端点（去尾部斜杠）。"""
    return f"{base_url.rstrip('/')}{_ENDPOINT}"


def _extract_results(payload: object) -> list[tuple[int, float]]:
    """从响应里取出 `(index, relevance_score)` 列表。"""
    if not isinstance(payload, dict):
        raise RerankError("重排服务返回了非对象响应", detail=type(payload).__name__)
    output = payload.get("output")
    if not isinstance(output, dict):
        raise RerankError("重排服务响应缺少 output 字段")
    results = output.get("results")
    if not isinstance(results, list):
        raise RerankError("重排服务响应缺少 output.results 字段")

    parsed: list[tuple[int, float]] = []
    for item in results:
        if not isinstance(item, dict):
            raise RerankError("重排服务的 results 元素不是对象")
        index = item.get("index")
        score = item.get("relevance_score")
        if not isinstance(index, int) or isinstance(index, bool):
            raise RerankError("重排服务的 results 缺少整数 index", detail=repr(item))
        if not isinstance(score, (int, float)) or isinstance(score, bool):
            raise RerankError("重排服务的 results 缺少数值 relevance_score", detail=repr(item))
        parsed.append((index, float(score)))
    return parsed


def usage_tokens(payload: object) -> int:
    """取出本次请求消耗的 token 数（拿不到就返回 0，不因为计量失败而报错）。"""
    if not isinstance(payload, dict):
        return 0
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return 0
    total = usage.get("total_tokens")
    if isinstance(total, int) and not isinstance(total, bool):
        return total
    return 0


class RerankClient:
    """`qwen3-rerank` 的薄封装（一次 HTTP 调用，无重试）。

    为什么不做重试：重排是**可选的增强步骤**，超时就该降级用初召回的顺序，
    而不是把用户挡在 3 次退避后面（课程"常见坑"里 5 秒 P99 就是这么来的）。
    需要重试的话由调用方决定。
    """

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str,
        model: str = DEFAULT_MODEL,
        timeout_s: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError(f"timeout_s 必须是正数，收到 {timeout_s}")
        self._api_key = api_key or None
        self._url = rerank_url(base_url)
        self._model = model
        self._timeout_s = timeout_s
        self._transport = transport
        self.calls = 0
        self.tokens = 0

    @property
    def model(self) -> str:
        """实际被调用的重排模型名（回显用，不参与排序）。"""
        return self._model

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> RerankClient:
        """从配置构造：`RERANK_API_KEY` 为空时回退到 `EMBEDDING_API_KEY`。"""
        resolved = settings or get_settings()
        key: str | None = None
        if resolved.rerank_api_key is not None:
            key = resolved.rerank_api_key.get_secret_value()
        elif resolved.embedding_api_key is not None:
            key = resolved.embedding_api_key.get_secret_value()
        return cls(
            api_key=key,
            base_url=resolved.rerank_api_base,
            model=resolved.rerank_model,
            timeout_s=resolved.rerank_timeout_s,
        )

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
    ) -> list[tuple[int, float]]:
        """把 `documents` 按与 `query` 的相关性重排，返回 `(原始下标, 分数)`。

        返回的是**原始下标**而不是文档内容：调用方手里的候选列表还带着
        chunk_id / page 这些溯源字段，用下标回填最省事，也不会因为文本重复而错位。
        """
        if self._api_key is None:
            raise RerankNotConfiguredError(
                "没有配置重排凭据：RERANK_API_KEY 为空，EMBEDDING_API_KEY 也没有",
                detail="在 .env 里设置 RERANK_API_KEY（或复用 EMBEDDING_API_KEY）",
            )
        if not documents:
            return []
        if len(documents) > MAX_CANDIDATES:
            raise ValueError(f"候选文档过多：{len(documents)} > {MAX_CANDIDATES}")
        if top_n is not None and top_n <= 0:
            raise ValueError(f"top_n 必须是正数，收到 {top_n}")

        body = {
            "model": self._model,
            "input": {"query": query, "documents": list(documents)},
            "parameters": {"top_n": top_n or len(documents), "return_documents": False},
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_s, transport=self._transport
            ) as client:
                response = await client.post(self._url, json=body, headers=headers)
        except httpx.HTTPError as exc:  # pragma: no cover - 分支由单测用假 transport 覆盖
            raise RerankError("调用重排服务失败", detail=str(exc)) from exc

        self.calls += 1
        if response.status_code >= 400:
            raise RerankError(
                f"重排服务返回 HTTP {response.status_code}",
                detail=response.text[:200],
            )

        payload: object = response.json()
        self.tokens += usage_tokens(payload)
        pairs = _extract_results(payload)
        for index, _score in pairs:
            if not 0 <= index < len(documents):
                raise RerankError(
                    "重排服务返回的下标越界",
                    detail=f"index={index}，候选数={len(documents)}",
                )
        pairs.sort(key=lambda item: (-item[1], item[0]))
        return pairs[:top_n] if top_n is not None else pairs


__all__ = [
    "DEFAULT_MODEL",
    "MAX_CANDIDATES",
    "MAX_DOCUMENT_TOKENS",
    "RerankClient",
    "rerank_url",
    "usage_tokens",
]

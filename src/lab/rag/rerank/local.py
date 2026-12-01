"""LM Studio 本地 reranker：`qwen3-reranker` 走 chat + logprobs 打分。

没有 `/v1/rerank`，改走 chat 模板问 yes/no，取 `top_logprobs`；必须 `enable_thinking=False`（否则 logprobs 为 null）。
`yes`/`Yes`/`YES` 是不同 token，概率要相加；`score = P(yes)/(P(yes)+P(no))`，只在本次请求内可比。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Final

import httpx
from pydantic import SecretStr

from lab.core.config import Settings
from lab.rag.errors import RerankError

#: 默认模型：4b 关掉 reasoning 后细粒度判别力最好（跨年 4/5，吞吐 22 ms）。
DEFAULT_MODEL: Final[str] = "qwen.qwen3-reranker-4b"

#: 单请求候选数上限。本地没有服务端硬限制，但一次塞太多会拖慢首 token。
MAX_CANDIDATES: Final[int] = 200

#: 判定指令（Qwen3-Reranker 官方 chat 模板的 system 段）。
_SYSTEM_PROMPT: Final[str] = (
    "Judge whether the Document meets the requirements based on the Query and the Instruct "
    'provided. Note that the answer can only be "yes" or "no".'
)

#: 任务指令（user 段的 `<Instruct>`）。
_DEFAULT_INSTRUCT: Final[str] = (
    "Given a web search query, retrieve relevant passages that answer the query"
)

#: 「是」的各种写法。**必须包含全部变体**：这些是不同 token，概率要相加。
_YES_TOKENS: Final[frozenset[str]] = frozenset(
    {"yes", "yes.", "Yes", "YES", " yes", "▁yes", "是", "对"}
)
#: 「否」的各种写法。
_NO_TOKENS: Final[frozenset[str]] = frozenset({"no", "no.", "No", "NO", " no", "▁no", "否", "不"})


def _token_mass(entries: Sequence[dict[str, Any]], wanted: frozenset[str]) -> float:
    """把语义等价但字面不同的 token 概率**相加**（不能折叠覆盖，见模块 docstring）。"""
    total = 0.0
    for entry in entries:
        token = entry.get("token")
        logprob = entry.get("logprob")
        if not isinstance(token, str) or not isinstance(logprob, (int, float)):
            continue
        if isinstance(logprob, bool):
            continue
        if token.strip() in wanted:
            total += math.exp(float(logprob))
    return total


def _extract_choice(payload: object) -> dict[str, Any]:
    """取出 `choices[0]`，顺便把「模型没按格式答」的错误信息说清楚。"""
    if not isinstance(payload, dict):
        raise RerankError("本地重排返回了非对象响应", detail=type(payload).__name__)
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise RerankError("本地重排响应缺少 choices", detail=str(payload)[:300])
    choice = choices[0]
    if not isinstance(choice, dict):
        raise RerankError("本地重排的 choices[0] 不是对象", detail=str(choice)[:200])
    return choice


def _score_from_choice(choice: dict[str, Any]) -> float:
    """从 `choices[0]` 里算 `P(yes) / (P(yes) + P(no))`。"""
    logprobs = choice.get("logprobs")
    if not isinstance(logprobs, dict):
        raise RerankError(
            "本地重排没有返回 logprobs，无法打分",
            detail=(
                "常见原因：模型按 reasoning 模型加载（会在 reasoning_content 里自言自语，"
                "logprobs 为 null）。请在 LM Studio 里关掉 reasoning / thinking，"
                "或用 chat_template_kwargs={'enable_thinking': False}"
            ),
        )
    content = logprobs.get("content")
    if not isinstance(content, list) or not content:
        raise RerankError("本地重排的 logprobs.content 为空")
    first = content[0]
    if not isinstance(first, dict):
        raise RerankError("本地重排的 logprobs.content[0] 不是对象")
    entries = first.get("top_logprobs")
    if not isinstance(entries, list) or not entries:
        raise RerankError("本地重排的 top_logprobs 为空（请求时忘了传 top_logprobs？）")

    p_yes = _token_mass(entries, _YES_TOKENS)
    p_no = _token_mass(entries, _NO_TOKENS)
    total = p_yes + p_no
    if total <= 0.0:
        # 模型既没说 yes 也没说 no：返回 0 而不是抛错，让整批还能排序。
        return 0.0
    return p_yes / total


class LocalRerankClient:
    """LM Studio 上的 `qwen3-reranker` 客户端；不重试，超时/失败由 `rerank_hits` 降级用粗排顺序。"""

    def __init__(
        self,
        *,
        base_url: str,
        model: str = DEFAULT_MODEL,
        api_key: SecretStr | str | None = None,
        instruct: str = _DEFAULT_INSTRUCT,
        timeout_s: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError(f"timeout_s 必须是正数，收到 {timeout_s}")
        if isinstance(api_key, SecretStr):
            api_key = api_key.get_secret_value()
        self._api_key: str | None = api_key or None
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._instruct = instruct
        self._timeout_s = timeout_s
        self._transport = transport
        self.calls = 0
        #: 本地推理不计费，但保持与 `RerankClient` 同名字段；上层的 tokens 差值算法因此不用改，恒为 0。
        self.tokens = 0

    @property
    def model(self) -> str:
        """实际被调用的重排模型名（回显用，不参与排序）。"""
        return self._model

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> LocalRerankClient:
        from lab.core.config import get_settings

        resolved = settings or get_settings()
        return cls(
            base_url=resolved.local_base_url,
            model=resolved.local_rerank_model,
            timeout_s=resolved.rerank_timeout_s,
        )

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
    ) -> list[tuple[int, float]]:
        """逐条打分后按分数降序（chat 模板是一对 query/document，N 条候选就是 N 次推理；4b 单次约 22ms）。"""
        if not documents:
            return []
        if len(documents) > MAX_CANDIDATES:
            raise ValueError(f"候选文档过多：{len(documents)} > {MAX_CANDIDATES}")
        if top_n is not None and top_n <= 0:
            raise ValueError(f"top_n 必须是正数，收到 {top_n}")

        scored: list[tuple[int, float]] = []
        async with httpx.AsyncClient(
            timeout=self._timeout_s, transport=self._transport, trust_env=False
        ) as client:
            for index, document in enumerate(documents):
                scored.append((index, await self._score_one(client, query, document)))
        self.calls += 1
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:top_n] if top_n is not None else scored

    async def _score_one(self, client: httpx.AsyncClient, query: str, document: str) -> float:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"<Instruct>: {self._instruct}\n<Query>: {query}\n\n<Document>: {document}"
                    ),
                },
            ],
            "max_tokens": 1,
            "temperature": 0.0,
            "logprobs": True,
            "top_logprobs": 20,
            # 关掉思考：4b 若开 reasoning 会返回 logprobs=null，整个打分失效。
            "chat_template_kwargs": {"enable_thinking": False},
        }
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            response = await client.post(
                f"{self._base_url}/chat/completions", json=body, headers=headers
            )
        except httpx.HTTPError as exc:
            raise RerankError("调用本地重排服务失败", detail=str(exc)) from exc
        if response.status_code >= 400:
            raise RerankError(
                f"本地重排服务返回 HTTP {response.status_code}",
                detail=(
                    f"{response.text[:300]}｜检查 LOCAL_BASE_URL={self._base_url} "
                    f"与模型 {self._model!r} 是否已加载"
                ),
            )
        try:
            payload: object = response.json()
        except ValueError as exc:
            raise RerankError("本地重排返回的不是 JSON", detail=response.text[:300]) from exc
        return _score_from_choice(_extract_choice(payload))


__all__ = ["DEFAULT_MODEL", "MAX_CANDIDATES", "LocalRerankClient"]

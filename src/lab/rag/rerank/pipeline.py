"""精排：把粗排候选交给 `qwen3-rerank` / 本地 reranker 重新排序。

失败一律降级：服务超时/没配 key 时返回粗排结果（`applied=False` + `reason`），不抛 502。
`overlap` = 重排后仍在原 top_n 里的比例，衡量"精排到底改了多少"。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Final, Protocol, cast

from lab.core.config import Settings
from lab.rag.errors import RerankError, RerankNotConfiguredError
from lab.rag.rerank.client import RerankClient
from lab.rag_settings import effective_settings

logger = logging.getLogger(__name__)

#: 送进 rerank 的候选数上限（课程口径 20：成本与覆盖率的平衡点，再往上收益递减、调用费线性涨）。
DEFAULT_CANDIDATES: Final[int] = 20

#: 少于两条时重排没有意义（没有"顺序"可改），跳过能省一次网络调用。
MIN_CANDIDATES: Final[int] = 2


class RerankableHit(Protocol):
    """能被精排的命中：需要 `content` 送模型、`chunk_id` 算重合率（`SearchHit`/`HybridHit` 都满足）。"""

    @property
    def chunk_id(self) -> int: ...

    @property
    def content(self) -> str: ...


class RerankCallable(Protocol):
    """精排客户端的最小契约（`RerankClient`、`LocalRerankClient` 与测试替身都满足）。"""

    @property
    def tokens(self) -> int: ...

    @property
    def model(self) -> str:
        """实际被调用的模型名；必须来自客户端对象（`local` 时是 `local_rerank_model`，不是配置里的 `rerank_model`）。"""
        ...

    async def rerank(
        self, query: str, documents: Sequence[str], *, top_n: int | None = None
    ) -> list[tuple[int, float]]: ...


@dataclass(frozen=True, slots=True)
class RerankOutcome[HitT: RerankableHit]:
    """一次精排的结果。`applied=False` 时 `hits` 就是传进来的粗排结果。"""

    hits: list[HitT]
    applied: bool
    candidates: int
    took_ms: float
    tokens: int
    overlap: float
    reason: str | None = None
    #: 实际调用的重排模型名；`applied=False` 时通常为 None（没真正走完一轮）。
    model: str | None = None


def _make_client(settings: Settings) -> RerankCallable:
    """按 `RERANK_PROVIDER` 造客户端：`api` = DashScope，`local` = LM Studio（两者接口一致，下游不用分支）。"""
    if settings.rerank_provider == "local":
        from lab.rag.rerank.local import LocalRerankClient

        return LocalRerankClient.from_settings(settings)
    return RerankClient.from_settings(settings)


def rerank_model_name(settings: Settings | None = None) -> str | None:
    """当前生效的重排模型名；`RERANK_ENABLED=false` 时为 None。

    走 `_make_client(...).model` 而不是拼 `settings.rerank_model`：`local` 时真正被调用的是 `local_rerank_model`。
    构造客户端不发网络请求，可安全用于只读端点；`settings` 缺省取 `effective_settings()`（`.env` + `data/rag.json`）。
    """
    resolved = settings if settings is not None else effective_settings()
    if not resolved.rerank_enabled:
        return None
    return _make_client(resolved).model


def _overlap_ratio(before: Sequence[RerankableHit], after: Sequence[RerankableHit]) -> float:
    """重排后仍在原 top_n 里的比例（按集合算，不看顺序）。"""
    if not after:
        return 0.0
    old = {hit.chunk_id for hit in before}
    kept = sum(1 for hit in after if hit.chunk_id in old)
    return kept / len(after)


async def rerank_hits[HitT: RerankableHit](
    query: str,
    hits: Sequence[HitT],
    *,
    top_n: int,
    candidates: int | None = None,
    client: RerankCallable | None = None,
    settings: Settings | None = None,
) -> RerankOutcome[HitT]:
    """对粗排结果做精排；任何异常都降级成"原顺序"，不抛给调用方。"""
    if top_n <= 0:
        raise ValueError(f"top_n 必须是正数，收到 {top_n}")

    # 缺省取 .env + data/rag.json 的合成结果：设置页改了候选数/开关，下一个请求就生效（客户端每次新建，无缓存）。
    resolved = settings or effective_settings()
    requested = candidates if candidates is not None else resolved.rerank_candidates
    limit = max(MIN_CANDIDATES, min(requested, len(hits)))

    def _skip(reason: str, *, ms: float = 0.0, model: str | None = None) -> RerankOutcome[HitT]:
        return RerankOutcome(
            hits=list(hits[:top_n]),
            applied=False,
            candidates=0,
            took_ms=round(ms, 2),
            tokens=0,
            overlap=1.0,
            reason=reason,
            model=model,
        )

    if not resolved.rerank_enabled:
        return _skip("rerank 已被配置关闭（RERANK_ENABLED=false）")
    if len(hits) < MIN_CANDIDATES:
        return _skip(f"候选只有 {len(hits)} 条，不足 {MIN_CANDIDATES} 条")

    pool = list(hits[:limit])
    used = client if client is not None else _make_client(resolved)
    tokens_before = used.tokens
    started = time.perf_counter()
    try:
        ranked = await used.rerank(query, [hit.content for hit in pool], top_n=top_n)
    except RerankNotConfiguredError:
        return _skip("没有配置重排凭据（RERANK_API_KEY / EMBEDDING_API_KEY）")
    except RerankError as exc:
        took = (time.perf_counter() - started) * 1000
        logger.warning("rerank 失败，降级为粗排顺序：%s", exc.message)
        # 失败时更要知道「本来要调哪个模型」—— 排查时第一个问题就是它。
        return _skip(f"重排服务不可用：{exc.message}", ms=took, model=used.model)
    took = (time.perf_counter() - started) * 1000

    # 服务端给的是"原始下标 + 分数"，按 index 还原（顺序不保证、可能少给）
    ranked_pairs = [(index, score) for index, score in ranked if 0 <= index < len(pool)]
    if not ranked_pairs:
        return _skip("重排服务没有返回可用结果", ms=took)

    ordered = [
        # dataclasses.replace 需要字段存在：两个命中类型都加了 `rerank_score`
        cast(HitT, replace(cast(Any, pool[index]), rerank_score=score))
        for index, score in sorted(ranked_pairs, key=lambda item: (-item[1], item[0]))
    ][:top_n]
    return RerankOutcome(
        hits=ordered,
        applied=True,
        candidates=len(pool),
        took_ms=round(took, 2),
        tokens=used.tokens - tokens_before,
        overlap=round(_overlap_ratio(hits[:top_n], ordered), 4),
        model=used.model,
    )

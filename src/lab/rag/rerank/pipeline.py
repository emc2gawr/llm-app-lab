"""W5-D3：精排（rerank）——把粗排候选交给 `qwen3-rerank` 重新排序。

三段式检索的第三段：

1. **粗排**：向量 + BM25 各召回 20 条，RRF 融合（`lab.rag.hybrid`）；
2. **精排**：本模块取前 `rerank_candidates`（默认 20）条送 `qwen3-rerank`，
   按 `relevance_score` 重排，只留 `top_n`（默认 = 请求的 `top_k`）条；
3. **生成**：M5 的事。

为什么值得多一次外部调用：RRF 只看排名，不知道"query 和这段文字到底有多贴"。
cross-encoder 把 query 和文档拼在一起过模型，能判断"这段在回答这个问题吗"；
代价是每对都要跑一次推理，所以只能用在 20 条候选上，不能对 1587 个切片全量重排。

为什么失败要降级而不是报错：重排是可选增强。服务超时 / 没配 key 时，用户应该
拿到粗排结果（还能用），而不是一个 502。降级事实写进 `applied=False` 与
`reason`，既能在响应里看见，也能被测试断言。

关于 `overlap`：重排后 top_n 里还有几条属于重排前的 top_n。它是"精排到底改了多少"
的度量 —— 一点都不改说明精排没起作用（候选本来就对），改得面目全非要警惕
（可能是分数失真）。课程 D3 要求的"前后对比"就是靠它 + 耗时 + tokens 三件事。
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

#: 送进 rerank 的候选数上限。20 是课程口径，也是"成本/覆盖率"的平衡点：
#: 再往上加，多数 query 的答案早在前 20 里了，收益递减而调用费线性涨。
DEFAULT_CANDIDATES: Final[int] = 20

#: 少于两条时重排没有意义（没有"顺序"可改），跳过能省一次网络调用。
MIN_CANDIDATES: Final[int] = 2


class RerankableHit(Protocol):
    """能被精排的命中：需要 `content` 送模型、`chunk_id` 算重合率。

    `SearchHit` 与 `HybridHit` 都满足；这里用结构类型而不是联合类型，
    是因为三种模式的命中类型不同，但精排逻辑完全一致。
    """

    @property
    def chunk_id(self) -> int: ...

    @property
    def content(self) -> str: ...


class RerankCallable(Protocol):
    """精排客户端的最小契约（`RerankClient` 与测试替身都满足）。

    把参数类型写成协议而不是具体类，测试就不必造 `httpx` 传输层。
    """

    @property
    def tokens(self) -> int: ...

    @property
    def model(self) -> str:
        """实际被调用的模型名。

        回显必须来自客户端对象：`RERANK_PROVIDER=local` 时调的是
        `local_rerank_model`，照着 `settings.rerank_model` 回显会显示一个
        从来没被调用过的名字（embedding 那边就是同一个错误，见 base.py）。
        """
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
    """按 `RERANK_PROVIDER` 造客户端：`api` = DashScope，`local` = LM Studio。

    两者接口一致（`tokens` + `async rerank`），所以下面的流程完全不用分支。
    """
    if settings.rerank_provider == "local":
        from lab.rag.rerank.local import LocalRerankClient

        return LocalRerankClient.from_settings(settings)
    return RerankClient.from_settings(settings)


def rerank_model_name(settings: Settings | None = None) -> str | None:
    """当前生效的重排模型名；`RERANK_ENABLED=false` 时为 None。

    走 `_make_client(...).model` 而不是照 `settings.rerank_model` 拼字符串：
    `RERANK_PROVIDER=local` 时真正被调用的是 `local_rerank_model`，
    照配置拼会显示一个从来没被调用过的名字 —— embedding 那边犯过同一个错
    （见 `lab.rag.embedding.base.Embedder.model` 的注释），这次不重犯。

    构造客户端不发网络请求，所以可以安全地用在只读端点里。

    `settings` 缺省时取 `effective_settings()`（`.env` + `data/rag.json` 的覆盖）：
    设置页里改了精排模型，只读端点立刻显示新名字。显式传入的 `settings` 优先，
    这样测试与 `rerank_hits(settings=...)` 的语义保持一致。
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

    # 缺省取「`.env` + `data/rag.json`」的合成结果：设置页里调了候选数/开关，
    # 下一个请求就该照新的来，不需要重启进程（rerank 客户端每次新建，没有缓存）。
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
        # 带上模型名：失败时更要知道「本来要调哪个」—— 排查时第一个问题就是它。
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

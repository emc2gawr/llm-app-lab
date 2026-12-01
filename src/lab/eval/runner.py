"""检索基线跑批与 badcase 归因；`run_eval` 只依赖 `Retriever`，不 import 数据库/HTTP，
真库跑批在 `scripts/eval_retrieval.py`。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from lab.eval.dataset import EvalCase


@dataclass(frozen=True, slots=True)
class ModeSpec:
    """一个待评测的检索配置；`rerank=False` 时 `coarse` 即最终结果，`rerank=True` 时 `coarse`
    是精排前候选池 —— badcase 归因靠它区分「检索没捞到」与「重排把对的挤掉」。
    """

    name: str
    mode: str
    rerank: bool = False
    rrf_k: int = 60
    candidates: int = 20


#: 四个基线；`hybrid_rerank` 是线上默认配置，必须覆盖。
MODES: tuple[ModeSpec, ...] = (
    ModeSpec(name="vector", mode="vector"),
    ModeSpec(name="bm25", mode="bm25"),
    ModeSpec(name="hybrid", mode="hybrid"),
    ModeSpec(name="hybrid_rerank", mode="hybrid", rerank=True),
)


@dataclass(frozen=True, slots=True)
class ModeRanking:
    """一条题在一个模式下的检索结果；`coarse` 只在 `rerank=True` 时有意义。"""

    case_id: str
    ranked: tuple[int, ...]
    coarse: tuple[int, ...] = ()
    elapsed_ms: float = 0.0


class Retriever(Protocol):
    """把一条样本检索成 chunk_id 排序；参数用整条 `EvalCase` 而非 question 字符串 ——
    `ModeRanking` 要带 `case_id`，靠 zip 位置回填会错位成查不出来的静默 bug。
    """

    def __call__(self, case: EvalCase, spec: ModeSpec) -> Awaitable[ModeRanking]: ...


@dataclass(frozen=True, slots=True)
class Badcase:
    """一条失败样本的归因，`kind` 四选一并按此优先级判定：`chunk` gold 切片本身不含答案
    （要点覆盖率 < 0.5，调检索救不回来）；`rerank` 粗排有 gold 精排后没了；`retrieval` 粗排就没有；`generation` 留给 D3。
    """

    case_id: str
    kind: str
    ranked: tuple[int, ...]
    gold: tuple[int, ...]
    detail: str


BAD_ATTRS = ("chunk", "rerank", "retrieval", "generation")


async def run_eval(
    cases: Sequence[EvalCase],
    *,
    retrieve: Retriever,
    specs: Sequence[ModeSpec] = MODES,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> dict[str, list[ModeRanking]]:
    """跑一遍全部题 × 全部模式；无答案题也跑（要验拒答），但不参与 Recall —— 由 `metrics.summarize` 按 gold 为空过滤。"""
    results: dict[str, list[ModeRanking]] = {spec.name: [] for spec in specs}
    total = len(cases) * len(specs)
    done = 0
    for spec in specs:
        for case in cases:
            ranking = await retrieve(case, spec)
            results[spec.name].append(ranking)
            done += 1
            if on_progress is not None:
                on_progress(spec.name, done, total)
    return results


def attribute_badcases(
    cases: Sequence[EvalCase],
    rankings: Sequence[ModeRanking],
    *,
    k: int,
    coverage: dict[str, float] | None = None,
) -> list[Badcase]:
    """把 top-k 没命中的题归到 `chunk` / `rerank` / `retrieval`；`coverage` 是
    `case_id -> 要点覆盖率`（来自 `d1_audit.json`），没有它只能判后两类。
    """
    by_id = {case.id: case for case in cases}
    hits = coverage or {}
    bad: list[Badcase] = []

    for ranking in rankings:
        case = by_id.get(ranking.case_id)
        if case is None or not case.gold_chunk_ids:
            continue
        gold_set = set(case.gold_chunk_ids)
        if gold_set & set(ranking.ranked[:k]):
            continue

        covered = hits.get(case.id)
        if covered is not None and covered < 0.5:
            bad.append(
                Badcase(
                    case_id=case.id,
                    kind="chunk",
                    ranked=ranking.ranked[:k],
                    gold=case.gold_chunk_ids,
                    detail=f"gold 切片自身要点覆盖率 {covered:.2f} < 0.5，答案不在这一片里",
                )
            )
            continue

        if ranking.coarse and gold_set & set(ranking.coarse):
            positions = [index + 1 for index, cid in enumerate(ranking.ranked) if cid in gold_set]
            gold_rank_in_coarse = min(
                index + 1 for index, cid in enumerate(ranking.coarse) if cid in gold_set
            )
            bad.append(
                Badcase(
                    case_id=case.id,
                    kind="rerank",
                    ranked=ranking.ranked[:k],
                    gold=case.gold_chunk_ids,
                    detail=(
                        f"粗排第 {gold_rank_in_coarse} 名有 gold，精排后掉出 top-{k}"
                        f"（最终名次：{positions or '未出现'}）"
                    ),
                )
            )
            continue

        bad.append(
            Badcase(
                case_id=case.id,
                kind="retrieval",
                ranked=ranking.ranked[:k],
                gold=case.gold_chunk_ids,
                detail=f"粗排 top-{len(ranking.coarse) or k} 里就没有 gold",
            )
        )

    return bad

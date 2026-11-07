"""跑批与 badcase 归因的单测。

归因逻辑是这个模块里唯一"有判断"的地方，也是最容易悄悄错的地方：
`rerank` 和 `retrieval` 的边界就是"粗排里有没有 gold"，写反了会让整份
badcase 报告指向错误的优化方向。
"""

from __future__ import annotations

from lab.eval.dataset import EvalCase
from lab.eval.runner import (
    MODES,
    Badcase,
    ModeRanking,
    ModeSpec,
    attribute_badcases,
    run_eval,
)


def _case(case_id: str, gold: tuple[int, ...], *, case_type: str = "factual") -> EvalCase:
    return EvalCase(
        id=case_id,
        type=case_type,
        difficulty="easy",
        question=f"问题 {case_id}",
        answer_points=("要点",),
        gold_chunk_ids=gold,
        cross_chunk=len(gold) >= 2,
    )


class FakeRetriever:
    """按 (question, spec.name) 返回预置排序，同时记录调用。"""

    def __init__(
        self, table: dict[str, tuple[int, ...]], *, coarse: dict[str, tuple[int, ...]] | None = None
    ):
        self._table = table
        self._coarse = coarse or {}
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, case: EvalCase, spec: ModeSpec) -> ModeRanking:
        self.calls.append((case.id, spec.name))
        key = f"{case.id}|{spec.name}" if f"{case.id}|{spec.name}" in self._table else case.id
        return ModeRanking(
            case_id=case.id,
            ranked=self._table.get(key, ()),
            coarse=self._coarse.get(key, ()),
            elapsed_ms=1.0,
        )


class TestModeSpecs:
    def test_has_four_baselines(self) -> None:
        assert [spec.name for spec in MODES] == ["vector", "bm25", "hybrid", "hybrid_rerank"]

    def test_only_last_one_reranks(self) -> None:
        assert [spec.name for spec in MODES if spec.rerank] == ["hybrid_rerank"]

    def test_default_pool_matches_ask_endpoint(self) -> None:
        # `/v1/ask` 的默认 RERANK_CANDIDATES 是 20；这里不一致的话比较就没意义
        assert all(spec.candidates == 20 for spec in MODES)


class TestRunEval:
    async def test_covers_every_case_and_mode(self) -> None:
        cases = [_case("f-001", (1,)), _case("f-002", (2,))]
        retriever = FakeRetriever({"f-001": (1,), "f-002": (2,)})

        results = await run_eval(cases, retrieve=retriever, specs=MODES)

        assert set(results) == {spec.name for spec in MODES}
        assert all(len(items) == 2 for items in results.values())
        assert len(retriever.calls) == 8  # 2 题 × 4 模式

    async def test_preserves_case_id_in_rankings(self) -> None:
        cases = [_case("f-001", (1,))]
        retriever = FakeRetriever({"f-001": (1,)})

        results = await run_eval(cases, retrieve=retriever, specs=MODES[:1])

        assert results["vector"][0].case_id == "f-001"

    async def test_progress_callback_fires_per_case(self) -> None:
        cases = [_case("f-001", (1,)), _case("f-002", (2,))]
        seen: list[tuple[str, int, int]] = []

        def progress(name: str, done: int, total: int) -> None:
            seen.append((name, done, total))

        await run_eval(
            cases,
            retrieve=FakeRetriever({"f-001": (1,), "f-002": (2,)}),
            specs=MODES[:1],
            on_progress=progress,
        )

        assert seen == [("vector", 1, 2), ("vector", 2, 2)]


class TestAttributeBadcases:
    def test_hit_is_not_a_badcase(self) -> None:
        cases = [_case("f-001", (7,))]
        rankings = [ModeRanking(case_id="f-001", ranked=(7,))]

        assert attribute_badcases(cases, rankings, k=5) == []

    def test_retrieval_when_coarse_misses(self) -> None:
        cases = [_case("f-001", (7,))]
        rankings = [ModeRanking(case_id="f-001", ranked=(1, 2), coarse=(1, 2))]

        result = attribute_badcases(cases, rankings, k=2)

        assert len(result) == 1
        assert result[0].kind == "retrieval"
        assert "没有 gold" in result[0].detail

    def test_rerank_when_coarse_has_gold(self) -> None:
        # 粗排第 2 名有 gold，精排后掉出 top-2 —— 这是重排的锅
        cases = [_case("f-001", (7,))]
        rankings = [ModeRanking(case_id="f-001", ranked=(1, 2), coarse=(1, 7))]

        result = attribute_badcases(cases, rankings, k=2)

        assert result[0].kind == "rerank"
        assert "粗排第 2 名有 gold" in result[0].detail

    def test_chunk_owns_priority_over_rerank(self) -> None:
        # 覆盖率 < 0.5 说明 gold 切片本身不含答案，不该赖到重排头上
        cases = [_case("f-001", (7,))]
        rankings = [ModeRanking(case_id="f-001", ranked=(1,), coarse=(7,))]

        result = attribute_badcases(cases, rankings, k=1, coverage={"f-001": 0.2})

        assert result[0].kind == "chunk"
        assert "0.20" in result[0].detail

    def test_high_coverage_does_not_trigger_chunk(self) -> None:
        cases = [_case("f-001", (7,))]
        rankings = [ModeRanking(case_id="f-001", ranked=(1,), coarse=(1,))]

        result = attribute_badcases(cases, rankings, k=1, coverage={"f-001": 1.0})

        assert result[0].kind == "retrieval"

    def test_without_coarse_data_falls_back_to_retrieval(self) -> None:
        # 非精排模式没有 coarse，无法区分"重排挤掉"和"根本没召回"
        cases = [_case("f-001", (7,))]
        rankings = [ModeRanking(case_id="f-001", ranked=(1,), coarse=())]

        assert attribute_badcases(cases, rankings, k=1)[0].kind == "retrieval"

    def test_no_answer_cases_are_skipped(self) -> None:
        cases = [_case("n-001", (), case_type="no_answer")]
        rankings = [ModeRanking(case_id="n-001", ranked=(1, 2, 3))]

        assert attribute_badcases(cases, rankings, k=5) == []

    def test_unknown_case_id_is_ignored(self) -> None:
        cases = [_case("f-001", (7,))]
        rankings = [ModeRanking(case_id="ghost", ranked=(1,))]

        assert attribute_badcases(cases, rankings, k=5) == []

    def test_badcase_carries_evidence(self) -> None:
        cases = [_case("m-001", (7, 8), case_type="multi_hop")]
        rankings = [ModeRanking(case_id="m-001", ranked=(1, 2, 3), coarse=(1, 2, 3))]

        item = attribute_badcases(cases, rankings, k=3)[0]

        assert isinstance(item, Badcase)
        assert item.gold == (7, 8)
        assert item.ranked == (1, 2, 3)

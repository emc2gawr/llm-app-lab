"""评测集加载与结构校验的单测。

重点是"坏数据必须在跑 120 条检索之前炸掉"，所以每个用例都是往一个合法集里
注入一种坏，断言 `DatasetError` 且错误消息里带得上具体 id。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lab.eval.dataset import (
    CASE_TYPES,
    EXPECTED_COUNTS,
    DatasetError,
    EvalCase,
    load_dataset,
    validate_cases,
)


def _case(
    case_id: str,
    *,
    case_type: str = "factual",
    difficulty: str = "easy",
    gold: tuple[int, ...] = (1,),
    hops: int | None = None,
    expected: str | None = None,
) -> EvalCase:
    return EvalCase(
        id=case_id,
        type=case_type,
        difficulty=difficulty,
        question="这是什么？",
        answer_points=("要点",),
        gold_chunk_ids=gold,
        cross_chunk=len(gold) >= 2,
        hops=hops,
        expected_behavior=expected,
    )


def _record(case: EvalCase) -> dict[str, object]:
    """把 EvalCase 反向序列化成 dataset.jsonl 的一行。"""
    payload: dict[str, object] = {
        "id": case.id,
        "type": case.type,
        "difficulty": case.difficulty,
        "question": case.question,
        "answer_points": list(case.answer_points),
        "gold_chunk_ids": list(case.gold_chunk_ids),
        "cross_chunk": case.cross_chunk,
    }
    if case.hops is not None:
        payload["hops"] = case.hops
    if case.expected_behavior is not None:
        payload["expected_behavior"] = case.expected_behavior
    return payload


def _write(path: Path, records: list[dict[str, object]]) -> Path:
    path.write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in records) + "\n",
        encoding="utf-8",
    )
    return path


def _full_set() -> list[EvalCase]:
    """造一个刚好 120 条、四类合规的集合，供"注入一种坏"用。"""
    cases: list[EvalCase] = []
    index = 0
    for case_type, count in EXPECTED_COUNTS.items():
        for _ in range(count):
            index += 1
            if case_type == "no_answer":
                cases.append(
                    _case(f"n-{index:03d}", case_type=case_type, gold=(), expected="abstain")
                )
            elif case_type == "multi_hop":
                cases.append(_case(f"m-{index:03d}", case_type=case_type, gold=(1, 2), hops=2))
            else:
                cases.append(_case(f"t-{index:03d}", case_type=case_type))
    return cases


class TestValidateCases:
    def test_full_set_passes(self) -> None:
        validate_cases(_full_set())

    def test_duplicate_id_rejected(self) -> None:
        cases = _full_set()
        cases[1] = _case(cases[0].id)
        with pytest.raises(DatasetError, match="id 重复"):
            validate_cases(cases)

    def test_unknown_type_rejected(self) -> None:
        cases = _full_set()
        cases[0] = _case(cases[0].id, case_type="opinion")
        with pytest.raises(DatasetError, match="未知 type"):
            validate_cases(cases)

    def test_wrong_count_rejected(self) -> None:
        cases = _full_set()[:-1]
        with pytest.raises(DatasetError, match="no_answer 应有 25 条"):
            validate_cases(cases)

    def test_no_answer_must_not_have_gold(self) -> None:
        cases = _full_set()
        cases[-1] = _case(cases[-1].id, case_type="no_answer", gold=(3,), expected="abstain")
        with pytest.raises(DatasetError, match="无答案题不该有 gold"):
            validate_cases(cases)

    def test_no_answer_must_declare_abstain(self) -> None:
        cases = _full_set()
        cases[-1] = _case(cases[-1].id, case_type="no_answer", gold=(), expected=None)
        with pytest.raises(DatasetError, match="expected_behavior='abstain'"):
            validate_cases(cases)

    def test_answerable_must_have_gold(self) -> None:
        cases = _full_set()
        cases[0] = _case(cases[0].id, gold=())
        with pytest.raises(DatasetError, match="必须有 gold_chunk_ids"):
            validate_cases(cases)

    def test_answerable_must_not_declare_behavior(self) -> None:
        cases = _full_set()
        cases[0] = _case(cases[0].id, expected="abstain")
        with pytest.raises(DatasetError, match="不该带 expected_behavior"):
            validate_cases(cases)

    def test_multihop_needs_two_hops(self) -> None:
        cases = _full_set()
        hops_index = next(i for i, case in enumerate(cases) if case.type == "multi_hop")
        cases[hops_index] = _case(cases[hops_index].id, case_type="multi_hop", gold=(1, 2), hops=1)
        with pytest.raises(DatasetError, match="hops 必须 >= 2"):
            validate_cases(cases)

    def test_non_multihop_must_not_have_hops(self) -> None:
        cases = _full_set()
        cases[0] = _case(cases[0].id, hops=2)
        with pytest.raises(DatasetError, match="非多跳题不该带 hops"):
            validate_cases(cases)

    def test_duplicate_gold_rejected(self) -> None:
        cases = _full_set()
        cases[0] = _case(cases[0].id, gold=(7, 7))
        with pytest.raises(DatasetError, match="有重复"):
            validate_cases(cases)

    def test_unknown_difficulty_rejected(self) -> None:
        cases = _full_set()
        cases[0] = _case(cases[0].id, difficulty="extreme")
        with pytest.raises(DatasetError, match="未知 difficulty"):
            validate_cases(cases)

    def test_too_long_question_rejected(self) -> None:
        cases = _full_set()
        cases[0] = EvalCase(
            id=cases[0].id,
            type="factual",
            difficulty="easy",
            question="问" * 501,
            answer_points=("要点",),
            gold_chunk_ids=(1,),
        )
        with pytest.raises(DatasetError, match="超过 500"):
            validate_cases(cases)

    def test_reports_multiple_problems_at_once(self) -> None:
        cases = _full_set()
        cases[0] = _case(cases[0].id, difficulty="extreme")
        cases[1] = _case(cases[1].id, gold=())
        with pytest.raises(DatasetError) as excinfo:
            validate_cases(cases)
        message = str(excinfo.value)
        assert "未知 difficulty" in message
        assert "必须有 gold_chunk_ids" in message


class TestLoadDataset:
    def test_reads_jsonl(self, tmp_path: Path) -> None:
        path = _write(tmp_path / "dataset.jsonl", [_record(case) for case in _full_set()])

        loaded = load_dataset(path)

        assert len(loaded) == 120
        assert set(item.type for item in loaded) == set(CASE_TYPES)

    def test_missing_file_raises(self, tmp_path: Path) -> None:
        with pytest.raises(DatasetError, match="评测集不存在"):
            load_dataset(tmp_path / "nope.jsonl")

    def test_bad_json_line_raises_with_lineno(self, tmp_path: Path) -> None:
        path = tmp_path / "dataset.jsonl"
        good = json.dumps(_record(_case("f-001")), ensure_ascii=False)
        path.write_text(good + "\n{不是 json}\n", encoding="utf-8")

        with pytest.raises(DatasetError, match="第 2 行"):
            load_dataset(path)

    def test_skips_blank_lines(self, tmp_path: Path) -> None:
        path = tmp_path / "dataset.jsonl"
        good = json.dumps(_record(_case("f-001")), ensure_ascii=False)
        path.write_text(good + "\n\n\n", encoding="utf-8")

        # 空行被跳过后只剩 1 条，结构校验该报"条数不对"；若没跳过会先报 JSON 错
        with pytest.raises(DatasetError, match="factual 应有 40 条"):
            load_dataset(path)

    def test_non_integer_gold_rejected(self, tmp_path: Path) -> None:
        record = _record(_case("f-001"))
        record["gold_chunk_ids"] = ["714"]
        path = _write(tmp_path / "dataset.jsonl", [record])

        with pytest.raises(DatasetError, match="非整数"):
            load_dataset(path)

    def test_bool_is_not_an_integer_gold(self, tmp_path: Path) -> None:
        # JSON 的 true 在 Python 里 isinstance(True, int) 为真，必须挡掉
        record = _record(_case("f-001"))
        record["gold_chunk_ids"] = [True]
        path = _write(tmp_path / "dataset.jsonl", [record])

        with pytest.raises(DatasetError, match="非整数"):
            load_dataset(path)

    def test_empty_answer_points_rejected(self, tmp_path: Path) -> None:
        record = _record(_case("f-001"))
        record["answer_points"] = []
        path = _write(tmp_path / "dataset.jsonl", [record])

        with pytest.raises(DatasetError, match="answer_points 必须是非空数组"):
            load_dataset(path)

    def test_non_object_line_rejected(self, tmp_path: Path) -> None:
        path = tmp_path / "dataset.jsonl"
        path.write_text("[1, 2, 3]" + chr(10), encoding="utf-8")

        with pytest.raises(DatasetError, match="不是 JSON 对象"):
            load_dataset(path)


class TestEvalCaseHelpers:
    def test_no_answer_flag(self) -> None:
        assert _case("n-001", case_type="no_answer", gold=(), expected="abstain").is_no_answer
        assert not _case("f-001").is_no_answer

    def test_gold_count(self) -> None:
        assert _case("m-001", case_type="multi_hop", gold=(1, 2), hops=2).gold_count == 2

"""评测集加载与结构校验。

`eval/dataset.jsonl` 是 W6 唯一的"标准答案"，所以加载时的校验要严：字段缺一个、
类型写错、条数不对，都要在跑 120 条检索之前炸掉，而不是跑到第 87 条才发现。

这里只做**纯结构**校验。chunk_id 是否真的在库里、表格题的 gold 是不是表格切片，
需要连库才能查，放在 `scripts/eval_retrieval.py` 里做（那里有 session）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: 四类题与课程要求的分层条数。改这两个常量等于改评测口径，要同步改 README。
CASE_TYPES = ("factual", "multi_hop", "table", "no_answer")
EXPECTED_COUNTS = {"factual": 40, "multi_hop": 30, "table": 25, "no_answer": 25}
DIFFICULTIES = ("easy", "medium", "hard")

#: `/v1/search` 的 `q` 上限是 500 字符；问题超了就跑不了 HTTP 那条路。
MAX_QUESTION_CHARS = 500


class DatasetError(ValueError):
    """评测集结构不对。消息里带具体 id 与原因，一次报全而不是报第一个。"""


@dataclass(frozen=True, slots=True)
class EvalCase:
    """一条评测样本。字段与 `eval/dataset.jsonl` 一一对应。"""

    id: str
    type: str
    difficulty: str
    question: str
    answer_points: tuple[str, ...]
    gold_chunk_ids: tuple[int, ...]
    cross_chunk: bool = False
    hops: int | None = None
    expected_behavior: str | None = None

    @property
    def is_no_answer(self) -> bool:
        """无答案题没有 gold，检索指标的分母里不含它。"""
        return self.type == "no_answer"

    @property
    def gold_count(self) -> int:
        return len(self.gold_chunk_ids)


def load_dataset(path: str | Path) -> list[EvalCase]:
    """读 JSONL 并校验。任何一行坏了都抛 `DatasetError`。"""
    source = Path(path)
    if not source.exists():
        raise DatasetError(f"评测集不存在：{source}")
    cases: list[EvalCase] = []
    for number, line in enumerate(source.read_text(encoding="utf-8").splitlines(), start=1):
        text = line.strip()
        if not text:
            continue
        try:
            payload: Any = json.loads(text)
        except json.JSONDecodeError as exc:
            raise DatasetError(f"{source.name} 第 {number} 行不是合法 JSON：{exc}") from exc
        cases.append(_to_case(payload, number))
    validate_cases(cases)
    return cases


def _require_text(payload: dict[str, Any], key: str, where: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise DatasetError(f"{where} 的字段 {key} 必须是非空字符串，实际是 {value!r}")
    return value


def _to_case(payload: Any, number: int) -> EvalCase:
    where = f"第 {number} 行"
    if not isinstance(payload, dict):
        raise DatasetError(f"{where} 不是 JSON 对象")
    case_id = _require_text(payload, "id", where)
    where = f"第 {number} 行（{case_id}）"

    raw_points = payload.get("answer_points")
    if not isinstance(raw_points, list) or not raw_points:
        raise DatasetError(f"{where} 的 answer_points 必须是非空数组")
    points: list[str] = []
    for item in raw_points:
        if not isinstance(item, str):
            raise DatasetError(f"{where} 的 answer_points 里有非字符串：{item!r}")
        points.append(item)

    raw_gold = payload.get("gold_chunk_ids", [])
    if not isinstance(raw_gold, list):
        raise DatasetError(f"{where} 的 gold_chunk_ids 必须是数组")
    gold: list[int] = []
    for item in raw_gold:
        if isinstance(item, bool) or not isinstance(item, int):
            raise DatasetError(f"{where} 的 gold_chunk_ids 里出现非整数：{item!r}")
        gold.append(item)

    hops = payload.get("hops")
    if hops is not None and (isinstance(hops, bool) or not isinstance(hops, int)):
        raise DatasetError(f"{where} 的 hops 必须是整数或 null，实际是 {hops!r}")

    expected = payload.get("expected_behavior")
    if expected is not None and not isinstance(expected, str):
        raise DatasetError(f"{where} 的 expected_behavior 必须是字符串或 null")

    cross = payload.get("cross_chunk", len(gold) >= 2)
    if not isinstance(cross, bool):
        raise DatasetError(f"{where} 的 cross_chunk 必须是布尔值，实际是 {cross!r}")

    return EvalCase(
        id=case_id,
        type=_require_text(payload, "type", where),
        difficulty=_require_text(payload, "difficulty", where),
        question=_require_text(payload, "question", where),
        answer_points=tuple(points),
        gold_chunk_ids=tuple(gold),
        cross_chunk=cross,
        hops=hops,
        expected_behavior=expected,
    )


def validate_cases(cases: list[EvalCase]) -> None:
    """结构 + 口径校验。全部问题一次报出来。"""
    problems: list[str] = []
    seen_ids: set[str] = set()
    counts: dict[str, int] = {name: 0 for name in CASE_TYPES}

    for case in cases:
        if case.id in seen_ids:
            problems.append(f"{case.id}：id 重复")
        seen_ids.add(case.id)

        if case.type not in CASE_TYPES:
            problems.append(f"{case.id}：未知 type {case.type!r}")
            continue
        counts[case.type] += 1

        if case.difficulty not in DIFFICULTIES:
            problems.append(f"{case.id}：未知 difficulty {case.difficulty!r}")
        if len(case.question) > MAX_QUESTION_CHARS:
            problems.append(f"{case.id}：问题 {len(case.question)} 字，超过 {MAX_QUESTION_CHARS}")

        if case.is_no_answer:
            if case.gold_chunk_ids:
                problems.append(f"{case.id}：无答案题不该有 gold，实际 {case.gold_chunk_ids}")
            if case.expected_behavior != "abstain":
                problems.append(f"{case.id}：无答案题必须 expected_behavior='abstain'")
        else:
            if not case.gold_chunk_ids:
                problems.append(f"{case.id}：有答案题必须有 gold_chunk_ids")
            if case.expected_behavior is not None:
                problems.append(f"{case.id}：有答案题不该带 expected_behavior")
            duplicated = len(set(case.gold_chunk_ids)) != len(case.gold_chunk_ids)
            if duplicated:
                problems.append(f"{case.id}：gold_chunk_ids 里有重复")

        if case.type == "multi_hop":
            if case.hops is None or case.hops < 2:
                problems.append(f"{case.id}：多跳题的 hops 必须 >= 2，实际 {case.hops!r}")
        elif case.hops is not None:
            problems.append(f"{case.id}：非多跳题不该带 hops")

    for name, expected in EXPECTED_COUNTS.items():
        if counts[name] != expected:
            problems.append(f"{name} 应有 {expected} 条，实际 {counts[name]} 条")

    if problems:
        head = "；".join(problems[:8])
        tail = f"（另有 {len(problems) - 8} 条问题）" if len(problems) > 8 else ""
        raise DatasetError(f"评测集校验失败：{head}{tail}")

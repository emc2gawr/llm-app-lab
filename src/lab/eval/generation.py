"""生成指标：faithfulness / answer_relevance / citation_hit / abstain_accuracy。
有效拒答 = `abstained or uncited or says_no_evidence`；只认 `abstained` 会把「自陈没有依据」算成该拒不拒。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from lab.eval.judge import CONFLICT, FAIL, PASS, UNKNOWN
from lab.rag.answer import ABSTAIN_MARKER as ABSTAIN_MARKER
from lab.rag.answer import looks_abstained as looks_abstained

#: 四个指标名，报告和 JSON 都用这套键。
METRIC_NAMES = ("faithfulness", "answer_relevance", "citation_hit", "abstain_accuracy")

#: `ABSTAIN_MARKER` / `looks_abstained` 从生产代码 `lab.rag.answer` 原样 re-export：评估与 `/v1/ask` 必须用同一份实现。


@dataclass(frozen=True, slots=True)
class GenRecord:
    """一次「检索 → 生成 → 判官」的完整记录。"""

    case_id: str
    case_type: str
    answer: str
    abstained: bool
    uncited: bool
    says_no_evidence: bool = False
    cited_ids: tuple[int, ...] = ()
    invalid_citations: tuple[int, ...] = ()
    gold_ids: tuple[int, ...] = ()
    #: 送进生成的 top-k 切片 id（按最终排名），人工校准据此取回正文。
    fed_chunk_ids: tuple[int, ...] = ()
    faithfulness: str = UNKNOWN
    answer_relevance: str = UNKNOWN
    cost_usd: float = 0.0
    elapsed_ms: float = 0.0

    @property
    def effective_abstain(self) -> bool:
        """有效拒答 = 后端阈值拒答 or 没给引用 or 正文自陈没有依据。"""
        return self.abstained or self.uncited or self.says_no_evidence

    @property
    def should_abstain(self) -> bool:
        """无答案题（gold 为空）才应该拒答。"""
        return not self.gold_ids


@dataclass(frozen=True, slots=True)
class GenSummary:
    """聚合后的生成指标；`abstain_accuracy` 分母是全部题（`no_answer` 也判对错），
    其余比率的分母见对应 `*_graded` / `*_checked` / `*_marked`。
    """

    total: int
    answerable: int
    no_answer: int
    abstained: int
    effective_abstain: int
    abstain_correct: int
    faithfulness_pass: int
    faithfulness_graded: int
    relevance_pass: int
    relevance_graded: int
    conflicts: int
    unknown: int
    citation_checked: int
    citation_hit: int
    citation_valid: int
    citation_marked: int
    cost_usd: float
    relevance_skipped: int = 0
    abstain_skipped: int = 0
    refusal_skipped: int = 0

    @property
    def abstain_accuracy(self) -> float:
        return self.abstain_correct / self.total if self.total else 0.0

    @property
    def faithfulness_rate(self) -> float:
        if not self.faithfulness_graded:
            return 0.0
        return self.faithfulness_pass / self.faithfulness_graded

    @property
    def relevance_rate(self) -> float:
        if not self.relevance_graded:
            return 0.0
        return self.relevance_pass / self.relevance_graded

    @property
    def citation_hit_rate(self) -> float:
        return self.citation_hit / self.citation_checked if self.citation_checked else 0.0

    @property
    def citation_valid_rate(self) -> float:
        return self.citation_valid / self.citation_marked if self.citation_marked else 0.0


def citation_hits(record: GenRecord) -> bool | None:
    """引用的切片里有没有 gold；没引用 / 没 gold 时返回 None（不进分母）。"""
    if record.abstained or not record.cited_ids or not record.gold_ids:
        return None
    return bool(set(record.cited_ids) & set(record.gold_ids))


def summarize_generation(records: Sequence[GenRecord]) -> GenSummary:
    """把逐条记录压成汇总：faithfulness / relevance 只在判官给出确定结论时进分母，
    conflict 与 unknown 单独计数（它们本身就是判官可信度的证据）；引用命中只算没拒答 + 有引用 + 有 gold 的题。
    """
    answerable = sum(1 for record in records if record.gold_ids)
    no_answer = sum(1 for record in records if not record.gold_ids)

    abstain_correct = sum(
        1 for record in records if record.effective_abstain == record.should_abstain
    )

    faith_pass = sum(1 for record in records if record.faithfulness == PASS)
    faith_graded = sum(1 for record in records if record.faithfulness in (PASS, FAIL))
    rel_pass = sum(1 for record in records if record.answer_relevance == PASS)
    rel_graded = sum(1 for record in records if record.answer_relevance in (PASS, FAIL))
    conflicts = sum(
        1 for record in records if CONFLICT in (record.faithfulness, record.answer_relevance)
    )
    # 无答案题的 relevance 按设计不判，单独计 skipped，否则 unknown 会被灌满、看不出判官可信度。
    abstain_skipped = sum(1 for record in records if record.abstained)
    # 自陈「没有依据」的答案按设计不送判官：判官会把「资料未给出 X」当成编造，对错由拒答准确率承担。
    refusal_skipped = sum(
        1 for record in records if record.says_no_evidence and not record.abstained
    )
    relevance_skipped = sum(
        1
        for record in records
        if record.answer_relevance == UNKNOWN and (not record.gold_ids or record.says_no_evidence)
    )
    unknown = sum(
        1
        for record in records
        if not record.abstained
        and not record.says_no_evidence
        and (
            record.faithfulness == UNKNOWN
            or (record.answer_relevance == UNKNOWN and bool(record.gold_ids))
        )
    )

    checked = 0
    hit = 0
    for record in records:
        outcome = citation_hits(record)
        if outcome is None:
            continue
        checked += 1
        if outcome:
            hit += 1

    # 引用有效性分母 = 出现 [n] 标记的题，分子 = 其中没有越界编号（指向不存在的资料号）的题。
    with_marks = [
        record
        for record in records
        if (record.cited_ids or record.invalid_citations) and not record.abstained
    ]
    marked = len(with_marks)
    valid = sum(1 for record in with_marks if not record.invalid_citations)

    return GenSummary(
        total=len(records),
        answerable=answerable,
        no_answer=no_answer,
        abstained=sum(1 for record in records if record.abstained),
        effective_abstain=sum(1 for record in records if record.effective_abstain),
        abstain_correct=abstain_correct,
        faithfulness_pass=faith_pass,
        faithfulness_graded=faith_graded,
        relevance_pass=rel_pass,
        relevance_graded=rel_graded,
        conflicts=conflicts,
        unknown=unknown,
        relevance_skipped=relevance_skipped,
        abstain_skipped=abstain_skipped,
        refusal_skipped=refusal_skipped,
        citation_checked=checked,
        citation_hit=hit,
        citation_valid=valid,
        citation_marked=marked,
        cost_usd=sum(record.cost_usd for record in records),
    )

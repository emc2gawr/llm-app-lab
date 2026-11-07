"""D3：生成指标 —— 把「答案好不好」拆成四个能算数的东西。

四个指标里有两个**不需要判官**，这是故意的：

- 拒答准确率：无答案题该拒、有答案题不该拒，纯确定性判断。
- 引用命中率：引用的切片是否落在 gold 上，也是确定性的。

只有 faithfulness 和 answer relevance 必须问模型。把能量化的先量化，判官
的预算和不确定性就都只花在真正需要它的地方 —— 判官判错了会污染结论，
而"引用是否命中 gold"这种事机器一秒钟就能算准。

**口径上有一个坑**（D2 实测发现）：`/v1/ask` 会出现 `abstained=false` 但
`citations=0 + uncited=true`、答案文本是「知识库里没有找到足够依据」的情况。
模型自己已经拒答了，只是没走后端那条拒答分支。所以「有效拒答」的判据必须是
`abstained or uncited`，只看 `abstained` 会把这种正确行为算成"该拒不拒"。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from lab.eval.judge import CONFLICT, FAIL, PASS, UNKNOWN

#: 四个指标名，报告和 JSON 都用这套键。
METRIC_NAMES = ("faithfulness", "answer_relevance", "citation_hit", "abstain_accuracy")

#: 模型自陈"没有依据"时用的固定话术（见 `lab.rag.answer.ABSTAIN_ANSWER`）。
ABSTAIN_MARKER = "没有找到足够依据"


def looks_abstained(answer: str) -> bool:
    """答案正文里有没有自陈"找不到依据"。

    这是第三种拒答信号。前两种（后端阈值拒答、没有引用）都是结构化的，
    但模型经常一边说"资料未给出 X"，一边把找到的那部分照常引用上 ——
    此时 `uncited=False`，只看前两种会把它算成"作答了"，把拒答率算低。
    """
    return ABSTAIN_MARKER in answer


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
    #: 送进生成的 top-k 切片 id（按最终排名）。人工校准要据此取回正文。
    fed_chunk_ids: tuple[int, ...] = ()
    faithfulness: str = UNKNOWN
    answer_relevance: str = UNKNOWN
    cost_usd: float = 0.0
    elapsed_ms: float = 0.0

    @property
    def effective_abstain(self) -> bool:
        """有效拒答：三种信号取或。

        后端阈值拒答、模型没给引用、模型在正文里自陈没有依据。
        只认前两种会把"诚实说不知道但顺手引了自己找到的那段"算成答错 ——
        实测 116 条作答里有 24 条是这种。
        """
        return self.abstained or self.uncited or self.says_no_evidence

    @property
    def should_abstain(self) -> bool:
        """无答案题（gold 为空）才应该拒答。"""
        return not self.gold_ids


@dataclass(frozen=True, slots=True)
class GenSummary:
    """聚合后的生成指标。分母写清楚，否则数字没法解释。"""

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
    """引用的切片里有没有 gold。没有引用 / 没有 gold 时返回 None（不进分母）。"""
    if record.abstained or not record.cited_ids or not record.gold_ids:
        return None
    return bool(set(record.cited_ids) & set(record.gold_ids))


def summarize_generation(records: Sequence[GenRecord]) -> GenSummary:
    """把逐条记录压成一个可汇报的汇总。

    - faithfulness / relevance 只在"判官给出了确定结论"的题上进分母；
      conflict 与 unknown 单独计数，它们本身就是判官可信度的证据。
    - 引用命中率只在"没拒答 + 有引用 + 有 gold"的题上算，分母写死在结果里。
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
    # 无答案题的 relevance 是"按设计不判"，不是"判官坏了"。
    # 分开统计，否则 unknown 会被这类题灌满，看不出尺子到底可不可信。
    abstain_skipped = sum(1 for record in records if record.abstained)
    # 自陈「没有依据」的答案按设计不送判官 —— 判官在这类否定陈述上不可信，
    # 会把「资料未给出 X」当成编造。这类答案的对错由拒答准确率单独承担。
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

    # 引用有效性只在「产出了引用标记」的答案上算：分母 = 有任何 [n] 标记的题，
    # 分子 = 其中没有越界编号（模型指着不存在的资料号）的题。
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

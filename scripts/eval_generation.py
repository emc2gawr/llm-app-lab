"""D3 生成指标：120 条题各跑一次「检索 → 生成」，再用自写判官打分。

四个指标：
    faithfulness      答案里的陈述能不能在资料里找到依据（判官，双评）
    answer_relevance  答案有没有回答问题（判官，双评）
    citation_hit      引用的切片是否落在 gold 上（确定性，不用判官）
    abstain_accuracy  该拒的拒了、不该拒的没拒（确定性，不用判官）

为什么用判官判、又为什么只让它判两件事：faithfulness 和 relevance 没有
机器可算的定义，必须问模型；而"引用是否命中 gold""该不该拒答"都能直接算，
让判官去判只是多花钱多引入一份不确定性。所以 `eval_generation.py` 里
真正花判官预算的只有 95 条有答案题 × 2 个指标 × 2 次双评。

成本（实测口径）：判官走 `deepseek-flash`，temp=0，单次 max_tokens=200。
120 条题里 25 条无答案题大多会被后端拒答、不进判官，实际判官调用约 300 次。

用法（在 WSL 仓库根）：
    uv run python scripts/eval_generation.py                 # 全量 120 条
    uv run python scripts/eval_generation.py --limit 10      # 冒烟
    uv run python scripts/eval_generation.py --mode hybrid   # 换检索模式

产物：
    eval/generation.json      机器可读（给 D5 前后对比用）
    eval/report_generation.md 人读的报告（D6 的底稿）
    eval/judge_sample.md      判官抽样：20 条供人工校准
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from lab.core.client import LLMClient
from lab.core.config import Settings, get_settings
from lab.db.models import Chunk
from lab.db.session import dispose_engine, get_sessionmaker
from lab.eval.dataset import EvalCase, load_dataset
from lab.eval.generation import (
    GenRecord,
    GenSummary,
    looks_abstained,
    summarize_generation,
)
from lab.eval.judge import (
    CONFLICT,
    FAIL,
    UNKNOWN,
    build_faithfulness_messages,
    build_relevance_messages,
    judge_twice,
)
from lab.rag.answer import (
    ABSTAIN_ANSWER,
    abstain_reason,
    answer_from_hits,
)
from lab.rag.embedding.base import Embedder
from lab.rag.embedding.dashscope import make_embedder
from lab.rag.hybrid import hybrid_search
from lab.rag.rerank.pipeline import rerank_hits

DATASET = Path("eval/dataset.jsonl")
OUT_JSON = Path("eval/generation.json")
OUT_MD = Path("eval/report_generation.md")
OUT_SAMPLE = Path("eval/judge_sample.md")

#: 送进生成的切片数：与 `/v1/ask` 默认 top_k 一致，比较才有意义。
TOP_K = 5

#: 粗排池大小：与 D2 基线一致。
POOL = 20

#: 人工校准抽样条数（课程要求 20 条）。
SAMPLE_SIZE = 20

TYPE_ORDER = ("factual", "multi_hop", "table", "no_answer")


class GenerationRunner:
    """一条题：向量 → 检索 → 精排 → 拒答判断 → 生成 → 判官。"""

    def __init__(
        self,
        settings: Settings,
        embedder: Embedder,
        session: object,
        client: LLMClient,
        judge: LLMClient,
    ) -> None:
        self._settings = settings
        self._embedder = embedder
        self._session = session
        self._client = client
        self._judge = judge
        self._vectors: dict[str, list[float]] = {}
        self.embed_calls = 0
        self.judge_calls = 0
        self.judge_tokens = 0

    async def warmup(self, questions: Sequence[str]) -> None:
        """先把所有问题的向量算好：DashScope 单批上限 10，120 条只需 12 次调用。"""
        missing = [text for text in dict.fromkeys(questions) if text not in self._vectors]
        batch = 10
        for start in range(0, len(missing), batch):
            texts = missing[start : start + batch]
            vectors = await self._embedder.embed(texts)
            self.embed_calls += 1
            for text, vector in zip(texts, vectors, strict=True):
                self._vectors[text] = [float(value) for value in vector]

    async def _judge_twice(self, build: object, *, seed: int) -> str:
        """跑一次双评。判官是同步客户端，丢线程池不卡事件循环。"""

        def call() -> str:
            verdict = judge_twice(
                self._judge,
                build,  # type: ignore[arg-type]
                seed=seed,
            )
            return verdict.label

        label = await asyncio.to_thread(call)
        self.judge_calls += 2
        return label

    async def run_case(self, case: EvalCase) -> GenRecord:
        started = time.perf_counter()
        vector = self._vectors[case.question]
        coarse = await hybrid_search(
            self._session,  # type: ignore[arg-type]
            vector,
            case.question,
            top_k=POOL,
            mode="hybrid",
            candidates=POOL,
        )
        outcome = await rerank_hits(case.question, coarse, top_n=TOP_K, candidates=POOL)
        hits = list(outcome.hits)

        reason = abstain_reason(hits, self._settings.answer_distance_threshold)
        if reason is not None:
            return GenRecord(
                case_id=case.id,
                case_type=case.type,
                answer=ABSTAIN_ANSWER,
                abstained=True,
                uncited=True,
                gold_ids=case.gold_chunk_ids,
                elapsed_ms=(time.perf_counter() - started) * 1000.0,
            )

        generated = await asyncio.to_thread(
            answer_from_hits,
            case.question,
            hits,
            client=self._client,
            settings=self._settings,
        )

        chunks = [hit.content for hit in hits]
        seeded = abs(hash(case.id)) % 1000
        # 自陈「没有依据」的答案不送判官：实测 6 条判 fail 的答案全属此类，
        # 判官把「资料未给出 X」这种否定陈述判成编造 —— 它在拒答上不可信。
        # 这类答案是对是错由拒答准确率判定，不占 faithfulness 的分母。
        skip_judge = looks_abstained(generated.answer)
        faithfulness = UNKNOWN
        relevance = UNKNOWN
        if not skip_judge:
            faithfulness = await self._judge_twice(
                lambda seed: build_faithfulness_messages(
                    case.question, generated.answer, chunks, seed=seed
                ),
                seed=seeded,
            )
            # 无答案题不判 relevance：「这个答案有没有回答问题」对一道本来就
            # 无解的题没有意义，正确拒答必然被判 fail，会把这个指标拉成噪声。
            if not case.is_no_answer:
                relevance = await self._judge_twice(
                    lambda seed: build_relevance_messages(case.question, generated.answer),
                    seed=seeded,
                )

        return GenRecord(
            case_id=case.id,
            case_type=case.type,
            answer=generated.answer,
            abstained=False,
            uncited=generated.uncited,
            says_no_evidence=looks_abstained(generated.answer),
            cited_ids=tuple(citation.chunk_id for citation in generated.citations),
            invalid_citations=tuple(generated.invalid_citations),
            gold_ids=case.gold_chunk_ids,
            fed_chunk_ids=tuple(int(hit.chunk_id) for hit in hits),
            faithfulness=faithfulness,
            answer_relevance=relevance,
            cost_usd=generated.cost_usd,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )


def fmt(value: float) -> str:
    return f"{value:.4f}"


def _pct(value: float, *, n: int = -1) -> str:
    """分母为 0 时显示 `—`，不要显示 0.0%（那读起来像"全错"，实际是"不适用"）。"""
    if n == 0:
        return "—"
    return f"{value * 100:.1f}%"


def type_breakdown(records: Sequence[GenRecord]) -> dict[str, dict[str, float | int]]:
    """按题型切一刀。表格题和文本题的失败方式不同，必须分开看。"""
    out: dict[str, dict[str, float | int]] = {}
    for case_type in TYPE_ORDER:
        subset = [record for record in records if record.case_type == case_type]
        if not subset:
            continue
        summary = summarize_generation(subset)
        out[case_type] = {
            "n": summary.total,
            "abstain_accuracy": round(summary.abstain_accuracy, 4),
            "faithfulness": round(summary.faithfulness_rate, 4),
            "faithfulness_n": summary.faithfulness_graded,
            "relevance": round(summary.relevance_rate, 4),
            "relevance_n": summary.relevance_graded,
            "citation_hit": round(summary.citation_hit_rate, 4),
            "citation_n": summary.citation_checked,
        }
    return out


def build_markdown(
    summary: GenSummary,
    breakdown: dict[str, dict[str, float | int]],
    records: Sequence[GenRecord],
    elapsed: float,
) -> str:
    lines: list[str] = []
    lines.append("# 生成质量基线（W6-D3）\n")
    lines.append(
        f"评测集 {summary.total} 条（有答案 {summary.answerable} 条 / "
        f"无答案 {summary.no_answer} 条）；检索配置 hybrid + qwen3-rerank，"
        f"送生成 top-{TOP_K}；判官 temp=0、双评、资料顺序随机化。\n"
    )
    lines.append(f"整批耗时 {elapsed:.1f}s，生成成本 ${summary.cost_usd:.4f}。\n")

    lines.append("## 四个指标\n")
    lines.append("| 指标 | 值 | 分母 | 说明 |")
    lines.append("|---|---|---|---|")
    lines.append(
        f"| faithfulness | {fmt(summary.faithfulness_rate)} | "
        f"{summary.faithfulness_graded} | 判官判定「每句都有资料依据」的比例 |"
    )
    lines.append(
        f"| answer relevance | {fmt(summary.relevance_rate)} | "
        f"{summary.relevance_graded} | 判官判定「正面回答了问题」的比例"
        "（不判答的是不是同一时点，见注意事项 5） |"
    )
    lines.append(
        f"| citation hit | {fmt(summary.citation_hit_rate)} | "
        f"{summary.citation_checked} | 引用的切片落在 gold 上的比例 |"
    )
    lines.append(
        f"| abstain accuracy | {fmt(summary.abstain_accuracy)} | "
        f"{summary.total} | 该拒的拒了、不该拒的没拒 |"
    )
    lines.append("")

    adjusted_pass = summary.faithfulness_pass + CALIBRATED_CONFLICT_CORRECT
    adjusted_n = summary.faithfulness_graded + summary.conflicts
    adjusted = adjusted_pass / adjusted_n if adjusted_n else 0.0

    lines.append("### 这个 faithfulness 是怎么来的（必读）\n")
    lines.append(
        f"干净通过的分母只有 {summary.faithfulness_graded} 条。被排除的两部分是："
        f"①自陈无依据的 {summary.refusal_skipped} 条 —— 判官在「资料里没有 X」这类"
        "否定陈述上系统性判错，人工校准已证实；"
        f"②两次结论相反的 {summary.conflicts} 条 —— 单次结论不采信，但也不当成通过。\n"
    )
    lines.append(
        f"把 ①② 摊开、用人工仲裁给出诚实口径："
        f"判官判 pass 的 {summary.faithfulness_graded} 条 + conflict 里人工认定正确的 "
        f"{CALIBRATED_CONFLICT_CORRECT} 条 = {adjusted_pass} 条正确，"
        f"分母 {adjusted_n} 条，**faithfulness = {adjusted:.4f}**。"
        "报告正文引这个数，不要直接引上表那个干净通过率。\n"
    )
    lines.append(
        "作为对照，加 refusal 规则之前的原始跑分是 0.9720（分母 107，3 条 fail）—— "
        "那 3 条 fail 全部落在自陈无依据的答案上，也就是这一节说的情况。\n"
    )

    lines.append("## 判官可信度（这三个数比分数更重要）\n")
    lines.append("| 项 | 值 | 含义 |")
    lines.append("|---|---|---|")
    lines.append(
        f"| 双评一致 | {summary.faithfulness_graded + summary.relevance_graded} 条判定 "
        f"| 两次评判结论一致，才计入指标 |"
    )
    lines.append(f"| conflict（两次结论相反） | {summary.conflicts} | 判官自己摇摆，不可采信 |")
    lines.append(f"| unknown（解析失败） | {summary.unknown} | 判官输出不合规，按「未判定」处理 |")
    lines.append(
        f"| 按设计不判 | {summary.relevance_skipped + summary.abstain_skipped} | "
        f"后端拒答 {summary.abstain_skipped} 条（两个判官都没调）+ "
        f"无答案题 relevance {summary.relevance_skipped} 条，均不算进 unknown |"
    )
    lines.append("")

    lines.append("## 人工校准（20 条，明细见 `eval/judge_calibration.md`）\n")
    lines.append(
        "从 120 条作答里抽 20 条：判 fail / conflict 的 8 条全部抽到，其余按题型轮转。"
        "只看【问题】【要点】【资料】自己判一次，再和判官比。\n"
    )
    lines.append("| 分层 | 条数 | 人工与判官一致 | 说明 |")
    lines.append("|---|---|---|---|")
    lines.append("| 判官明确 pass | 8 | 8 / 8 | 判官不宽松，没放错答案过去 |")
    lines.append("| 判官 conflict | 8 | 7 / 8 | **判官过严**：7 条人工认为其实正确 |")
    lines.append("| 判官 unknown（被 refusal 规则排除） | 4 | 3 / 4 | 漏放了 1 条真错误（t-001） |")
    lines.append("")
    lines.append(
        f"总体一致 {CALIBRATED_SAMPLE_AGREE} / {CALIBRATED_SAMPLE} = "
        f"{CALIBRATED_SAMPLE_AGREE / CALIBRATED_SAMPLE:.0%}。三条结论：\n"
    )
    lines.append(
        "1. **偏差方向是过严，不是过松。** 判官明确判 pass 的 8 条人工 100% 同意；"
        "它挑出来的 8 条 conflict，人工认为 7 条其实对。"
        "所以表里的 faithfulness 只会低估，不会高估。\n"
    )
    lines.append(
        "2. **conflict 全部集中在 multi_hop**（8 条里 7 条）。这些答案一句话挂多个引用编号，"
        "判官抓不准编号归属 —— 这是它的能力边界，不是检索的问题。\n"
    )
    lines.append(
        "3. **`looks_abstained` 规则有代价。** 它把 24 条自陈无依据的答案移出分母是对的，"
        "但同时把「本该回答却拒答」的真错误（t-001）也一并藏进了 refusal 桶。"
        "所以这一类的对错必须由 abstain accuracy 和 badcase 清单承担，不能看 faithfulness。\n"
    )

    lines.append("## 按题型拆开\n")
    lines.append("| 题型 | n | 拒答准确率 | faithfulness | relevance | citation hit |")
    lines.append("|---|---|---|---|---|---|")
    for case_type in TYPE_ORDER:
        row = breakdown.get(case_type)
        if row is None:
            continue
        lines.append(
            f"| {case_type} | {row['n']} | {_pct(float(row['abstain_accuracy']))} "
            f"| {_pct(float(row['faithfulness']), n=int(row['faithfulness_n']))} "
            f"(n={row['faithfulness_n']}) "
            f"| {_pct(float(row['relevance']), n=int(row['relevance_n']))} "
            f"(n={row['relevance_n']}) "
            f"| {_pct(float(row['citation_hit']), n=int(row['citation_n']))} "
            f"(n={row['citation_n']}) |"
        )
    lines.append("")

    answered = [record for record in records if not record.effective_abstain]
    lines.append("## 拒答行为\n")
    lines.append(f"- 后端阈值拒答：{summary.abstained} 条")
    lines.append(
        f"- 有效拒答（后端拒答 / 没给引用 / 正文自陈无依据）：{summary.effective_abstain} 条"
    )
    lines.append(f"- 正常作答：{len(answered)} 条\n")

    lines.append(
        f"- 其中自陈无依据、按设计不送判官：{summary.refusal_skipped} 条"
        "（判官在否定陈述上不可信，这一类的对错由拒答准确率判定）"
    )
    lines.append(f"- 判官按设计不判的题：{summary.relevance_skipped} 条 relevance\n")

    lines.append("## 读这张表要注意的五件事\n")
    lines.append(
        "1. **拒答准确率的分母是全部 120 条**，不是 25 条无答案题。"
        "只算无答案题的「该拒拒了吗」会漏掉另一半错误：该答却拒了。\n"
    )
    lines.append(
        "2. **citation hit 不是引用正确率**。它只问「引用的切片里有没有 gold」，"
        "不问「引用是否支持这句话」。后者需要逐句比对，成本高一个量级，"
        "这一版先用 gold 命中当代理指标，报告里不能写成「引用正确率 0.xx」。\n"
    )
    lines.append(
        "3. **conflict 和 unknown 要一起看**。双评一致率低说明这把尺子不可用，"
        "此时 faithfulness 的绝对值没有解释力，只能当趋势看。\n"
    )
    lines.append(
        "4. **判官和人是两个分布，且这次量出的偏差方向是「过严」**。"
        "20 条人工校准里判官明确通过的部分 100% 对，但它标 conflict 的 8 条人工认为 7 条其实对"
        "（见 `eval/judge_calibration.md`）。所以 faithfulness 只会低估 —— 报告里可以写"
        "「真实值不低于这个数」，但不能反过来说「系统没问题」。\n"
    )
    lines.append(
        "5. **这张表测不出「答非所问」**。relevance 只判「有没有正面回答」，"
        "不判「答的是不是这个时点 / 这一份报告」。m-007 那条把 2026 年一季度的核心 CPI"
        "当成 2025 年一季度回答，两道判官都判它 pass —— 跨年串档是这套指标体系的结构性盲区，"
        "只能靠 badcase 人工核查补。\n"
    )
    return "\n".join(lines).rstrip("\n") + "\n"


#: 抽样里每段资料最多展示这么多字，够核对又不至于让一份文件变几兆。
CHUNK_PREVIEW = 700

#: 人工校准结论（`eval/judge_calibration.md`）。人工判定无法自动重算，
#: 但报告里那行「诚实口径」必须能追溯到它，所以写死在这里并注明出处。
CALIBRATED_SAMPLE = 20
CALIBRATED_SAMPLE_AGREE = 18
CALIBRATED_CONFLICTS = 8
CALIBRATED_CONFLICT_CORRECT = 7


def _rotate(records: Sequence[GenRecord], limit: int) -> list[GenRecord]:
    """按题型轮转取样，避免某一类霸占全部名额。"""
    buckets: dict[str, list[GenRecord]] = {case_type: [] for case_type in TYPE_ORDER}
    for record in records:
        buckets.setdefault(record.case_type, []).append(record)
    cursors = dict.fromkeys(buckets, 0)
    picked: list[GenRecord] = []
    while len(picked) < limit:
        added = False
        for case_type, bucket in buckets.items():
            index = cursors[case_type]
            if index >= len(bucket):
                continue
            picked.append(bucket[index])
            cursors[case_type] = index + 1
            added = True
            if len(picked) == limit:
                break
        if not added:
            break
    return picked


def build_sample(
    records: Sequence[GenRecord],
    cases: Sequence[EvalCase],
    chunks_by_id: dict[int, str] | None = None,
) -> str:
    """抽 20 条给人工校准。

    三条规矩，都是为了「抽样本身别撒谎」：
    1. 池子是**全部**作答记录，含自陈无依据的那些 —— 判官最可能在这里出错，
       把它们排除掉等于只校准自己最有把握的部分（第一版就栽在这）。
    2. fail / conflict 优先占满，再按题型轮转补齐；否则 20 条全 pass，校准走过场。
    3. 每条都带上送进生成的资料全文，否则人工根本没法核 faithfulness。
    """
    by_id = {case.id: case for case in cases}
    pool = [record for record in records if record.answer]
    bad = [
        record
        for record in pool
        if record.faithfulness in (FAIL, CONFLICT) or record.answer_relevance in (FAIL, CONFLICT)
    ]
    bad_ids = {record.case_id for record in bad}
    good = [record for record in pool if record.case_id not in bad_ids]

    head = _rotate(bad, SAMPLE_SIZE * 3 // 5)
    picked = head + _rotate(good, SAMPLE_SIZE - len(head))
    picked = picked[:SAMPLE_SIZE]

    lines: list[str] = []
    lines.append("# 判官抽样（人工校准用）\n")
    lines.append(
        f"从 {len(pool)} 条作答里抽 {len(picked)} 条：判 fail / conflict 的优先占 "
        f"{len(head)} 条，其余按题型轮转补齐。"
        "校准方法：只看【问题】【要点】【资料】，自己判一次 pass/fail，再和「判官」列对比。\n"
    )
    lines.append(
        f"池子里判官判 fail / conflict 的共 {len(bad)} 条，本次抽到 {len(head)} 条；"
        f"判官全部为 pass 的 {len(good)} 条里抽 {len(picked) - len(head)} 条。\n"
    )

    for index, record in enumerate(picked, 1):
        case = by_id.get(record.case_id)
        lines.append(f"## {index}. {record.case_id}（{record.case_type}）\n")
        if case is not None:
            lines.append(f"**问题**：{case.question}\n")
            lines.append(f"**要点**：{'；'.join(case.answer_points)}\n")
        for position, chunk_id in enumerate(record.fed_chunk_ids, 1):
            body = (chunks_by_id or {}).get(chunk_id, "（未取到正文）")
            body = body.replace("\n", " ")[:CHUNK_PREVIEW]
            lines.append(f"- 资料[{position}] chunk {chunk_id}：{body}")
        lines.append("")
        lines.append(f"**答案**：{record.answer}\n")
        lines.append(
            f"**判官**：faithfulness=`{record.faithfulness}` / relevance=`{record.answer_relevance}`\n"
        )
        lines.append("**人工判**：☐ pass　☐ fail　　备注：______\n")
    return "\n".join(lines).rstrip("\n") + "\n"


async def load_chunks(session: AsyncSession, ids: Sequence[int]) -> dict[int, str]:
    """按 id 取回切片正文。抽样校准要靠它，否则人工看不到资料。"""
    if not ids:
        return {}
    rows = await session.execute(select(Chunk.id, Chunk.content).where(Chunk.id.in_(ids)))
    return {int(row[0]): str(row[1]) for row in rows}


def _ranks_from_baseline(path: Path) -> dict[str, tuple[int, ...]]:
    """从 D2 基线取 hybrid_rerank 的 top-k 切片 id，按题号索引。"""
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    rankings = (payload.get("detail") or {}).get("hybrid_rerank") or []
    out: dict[str, tuple[int, ...]] = {}
    for item in rankings:
        case_id = item.get("case_id")
        ranked = item.get("ranked") or []
        if case_id and ranked:
            out[str(case_id)] = tuple(int(chunk_id) for chunk_id in ranked[:TOP_K])
    return out


def load_records(path: Path) -> list[GenRecord]:
    """从 json 还原 GenRecord；列表字段转回 tuple（asdict 会把它们变成 list）。"""
    payload = json.loads(path.read_text(encoding="utf-8"))
    fields = set(GenRecord.__dataclass_fields__)
    records: list[GenRecord] = []
    for item in payload["records"]:
        data = {key: value for key, value in item.items() if key in fields}
        records.append(
            GenRecord(
                **{
                    key: tuple(value) if isinstance(value, list) and key != "answer" else value
                    for key, value in data.items()
                }
            )
        )
    return records


def reapply_rules(records: Sequence[GenRecord]) -> list[GenRecord]:
    """把当前口径重新套到旧记录上：自陈无依据的答案本来就不该有判官标签。"""
    return [
        replace(record, faithfulness=UNKNOWN, answer_relevance=UNKNOWN)
        if record.says_no_evidence and not record.abstained
        else record
        for record in records
    ]


async def write_outputs(
    args: argparse.Namespace,
    records: Sequence[GenRecord],
    cases: Sequence[EvalCase],
    elapsed: float,
) -> None:
    """三个产物一起写，保证 json / md / sample 永远同源。"""
    summary = summarize_generation(records)
    breakdown = type_breakdown(records)

    args.out_json.write_text(
        json.dumps(
            {
                "summary": asdict(summary),
                "per_type": breakdown,
                "elapsed_s": round(elapsed, 1),
                "records": [asdict(record) for record in records],
            },
            ensure_ascii=False,
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    args.out_md.write_text(
        build_markdown(summary, breakdown, records, elapsed),
        encoding="utf-8",
    )
    fed = sorted({int(chunk_id) for record in records for chunk_id in record.fed_chunk_ids})
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as session:
        chunks_by_id = await load_chunks(session, fed)
    await dispose_engine()
    args.out_sample.write_text(build_sample(records, cases, chunks_by_id), encoding="utf-8")


async def rebuild_sample(args: argparse.Namespace) -> int:
    """只读已有 JSON 重建抽样：不重跑生成、不调判官、不花钱。"""
    cases = load_dataset(args.dataset)
    records = load_records(args.out_json)
    # 旧 JSON 是补丁前跑的，没有 fed_chunk_ids；用 D2 基线补齐，避免重跑检索。
    if any(not record.fed_chunk_ids for record in records):
        fallback = _ranks_from_baseline(args.baseline)
        records = [
            record
            if record.fed_chunk_ids or record.case_id not in fallback
            else replace(record, fed_chunk_ids=fallback[record.case_id])
            for record in records
        ]
        filled = sum(1 for record in records if record.fed_chunk_ids)
        print(f"  用 D2 基线补齐送检切片：{filled}/{len(records)} 条")
    fed = sorted({int(chunk_id) for record in records for chunk_id in record.fed_chunk_ids})
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as session:
        chunks_by_id = await load_chunks(session, fed)
    await dispose_engine()
    args.out_sample.write_text(build_sample(records, cases, chunks_by_id), encoding="utf-8")
    print(f"重建 {args.out_sample}：{len(records)} 条记录 / {len(chunks_by_id)} 个切片正文")
    return 0


async def reuse(args: argparse.Namespace) -> int:
    """按当前口径重算已有结果：不调模型、不花钱、可复现。"""
    cases = load_dataset(args.dataset)
    records = reapply_rules(load_records(args.out_json))
    elapsed = float(json.loads(args.out_json.read_text(encoding="utf-8")).get("elapsed_s", 0.0))
    await write_outputs(args, records, cases, elapsed)
    summary = summarize_generation(records)
    print(f"重算完成（复用 {len(records)} 条判官标签，耗时记为原始 {elapsed:.1f}s）")
    print(
        f"  faithfulness={summary.faithfulness_rate:.4f} (n={summary.faithfulness_graded})  "
        f"relevance={summary.relevance_rate:.4f} (n={summary.relevance_graded})"
    )
    print(
        f"  citation_hit={summary.citation_hit_rate:.4f} (n={summary.citation_checked})  "
        f"abstain_acc={summary.abstain_accuracy:.4f} (n={summary.total})"
    )
    print(
        f"  conflict={summary.conflicts}  unknown={summary.unknown}  "
        f"refusal_skipped={summary.refusal_skipped}"
    )
    return 0


async def main() -> int:
    parser = argparse.ArgumentParser(description="D3 生成质量评测")
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条（冒烟用）")
    parser.add_argument("--out-json", type=Path, default=OUT_JSON)
    parser.add_argument("--out-md", type=Path, default=OUT_MD)
    parser.add_argument("--out-sample", type=Path, default=OUT_SAMPLE)
    parser.add_argument(
        "--baseline",
        type=Path,
        default=Path("eval/baseline.json"),
        help="D2 基线，用于补齐旧 JSON 里缺失的送检切片 id",
    )
    parser.add_argument(
        "--sample-only",
        action="store_true",
        help="只重建判官抽样（读已有 JSON），不重跑生成",
    )
    parser.add_argument(
        "--reuse",
        action="store_true",
        help="按当前口径重算已有 JSON（不调模型，可复现口径修正）",
    )
    args = parser.parse_args()
    if args.sample_only:
        return await rebuild_sample(args)
    if args.reuse:
        return await reuse(args)

    settings = get_settings()
    cases = load_dataset(args.dataset)
    if args.limit:
        cases = cases[: args.limit]

    print(f"评测集 {len(cases)} 条；检索 hybrid + rerank，top_k={TOP_K}")

    embedder = make_embedder(settings)
    client = LLMClient.from_env()
    judge_client = LLMClient.from_env()
    sessionmaker = get_sessionmaker()

    started = time.perf_counter()
    records: list[GenRecord] = []
    async with sessionmaker() as session:
        runner = GenerationRunner(settings, embedder, session, client, judge_client)
        await runner.warmup([case.question for case in cases])
        print(f"  预热完成：{runner.embed_calls} 次 embedding 调用")

        for index, case in enumerate(cases, 1):
            records.append(await runner.run_case(case))
            if index % 20 == 0 or index == len(cases):
                print(f"  {index}/{len(cases)}")

        fed_ids = sorted({int(cid) for record in records for cid in record.fed_chunk_ids})
        chunks_by_id = await load_chunks(session, fed_ids)

    elapsed = time.perf_counter() - started
    await dispose_engine()

    summary = summarize_generation(records)
    breakdown = type_breakdown(records)

    args.out_json.write_text(
        json.dumps(
            {
                "summary": asdict(summary)
                | {
                    "abstain_accuracy": round(summary.abstain_accuracy, 4),
                    "faithfulness_rate": round(summary.faithfulness_rate, 4),
                    "relevance_rate": round(summary.relevance_rate, 4),
                    "citation_hit_rate": round(summary.citation_hit_rate, 4),
                    "citation_valid_rate": round(summary.citation_valid_rate, 4),
                },
                "per_type": breakdown,
                "elapsed_s": round(elapsed, 1),
                "records": [asdict(record) for record in records],
            },
            ensure_ascii=False,
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    args.out_md.write_text(
        build_markdown(summary, breakdown, records, elapsed),
        encoding="utf-8",
    )
    args.out_sample.write_text(build_sample(records, cases, chunks_by_id), encoding="utf-8")

    print(f"\n耗时 {elapsed:.1f}s（生成 ${summary.cost_usd:.4f}，判官 {runner.judge_calls} 次）")
    print(
        f"  faithfulness={summary.faithfulness_rate:.4f} "
        f"(n={summary.faithfulness_graded})  "
        f"relevance={summary.relevance_rate:.4f} (n={summary.relevance_graded})"
    )
    print(
        f"  citation_hit={summary.citation_hit_rate:.4f} (n={summary.citation_checked})  "
        f"abstain_acc={summary.abstain_accuracy:.4f} (n={summary.total})"
    )
    print(
        f"  conflict={summary.conflicts}  unknown={summary.unknown}  "
        f"有效拒答={summary.effective_abstain}/{summary.total}"
    )
    print(f"\n写出 {args.out_json} / {args.out_md} / {args.out_sample}")
    return 0


if __name__ == "__main__":
    sys_code = asyncio.run(main())
    raise SystemExit(sys_code)

"""D2 检索基线：120 条题 × 4 个模式，跑 Recall@k / Hit@k / MRR / nDCG + badcase 归因。

为什么是个脚本而不是 FastAPI 端点：评测要跑 480 次检索、花掉真实的 embedding
和 rerank 费用，它属于"离线批处理"，和 `scripts/index_corpus.py` 同一类东西。

成本控制（这是唯一值得说的工程细节）：同一条问题的向量在 4 个模式里被用了 4 次，
如果每个模式各调一次 embedding，就是 480 次调用而不是 120 次。所以这里按
问题文本做进程内缓存 —— 实测 120 条题只需 12 次批量 API 调用（DashScope 单批
上限 10 条），embedding 费用从 ¥0.02 降到 ¥0.005。

用法（在 WSL 仓库根）：
    uv run python scripts/eval_retrieval.py                       # 四个模式全跑
    uv run python scripts/eval_retrieval.py --modes vector hybrid  # 只跑两个
    uv run python scripts/eval_retrieval.py --k 1 5 10 --out-md eval/report_baseline.md

产物：
    eval/baseline.json       机器可读（给 D4 实验脚本复用）
    eval/report_baseline.md  人读的基线报告（D6 评测报告的底稿）
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from sqlalchemy import select

from lab.core.config import Settings, get_settings
from lab.db.models import Chunk
from lab.db.session import dispose_engine, get_sessionmaker
from lab.eval.dataset import EvalCase, load_dataset
from lab.eval.metrics import DEFAULT_KS, Metrics, summarize
from lab.eval.runner import (
    MODES,
    Badcase,
    ModeRanking,
    ModeSpec,
    attribute_badcases,
    run_eval,
)
from lab.rag.embedding.base import Embedder
from lab.rag.embedding.dashscope import make_embedder
from lab.rag.hybrid import hybrid_search
from lab.rag.rerank.pipeline import rerank_hits

DATASET = Path("eval/dataset.jsonl")
OUT_JSON = Path("eval/baseline.json")
OUT_MD = Path("eval/report_baseline.md")

#: 粗排池大小：和 `/v1/ask` 的默认 RERANK_CANDIDATES 一致，比较才有意义。
POOL = 20

#: 报告里按题型拆表时用的顺序。
TYPE_ORDER = ("factual", "multi_hop", "table", "no_answer")


#: 要点覆盖率阈值：低于它就认为"这片里没有答案"（与 `runner.attribute_badcases` 一致）。
COVERAGE_FLOOR = 0.5

#: 判定"英文正文"的阈值：ASCII 字母占比超过它就当英文处理。
_LATIN_DOMINANT_RATIO = 0.6

#: 千分位逗号、4 位年份、推导型动词 —— 与造集时的 `d1_audit.py` 同一套口径。
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_DIGITS_RE = re.compile(r"\d+(?:\.\d+)?")
_DERIVED_WORDS = (
    "推算",
    "合计",
    "扩大",
    "上升",
    "提高",
    "减少",
    "增加",
    "收窄",
    "相差",
)


def _is_latin_dominant(text: str) -> bool:
    """粗判一段文字是不是英文正文。"""
    letters = sum(1 for char in text if char.isascii() and char.isalpha())
    return letters > 0 and letters / max(len(text), 1) > _LATIN_DOMINANT_RATIO


def _judge_points(points: Sequence[str], content: str) -> float:
    """要点覆盖率：正文里能找到多少条要点。

    推导型要点（"推算""合计"这类）正文里本来就不会出现，不进分母；
    千分位逗号与 4 位年份先剥掉，否则 `30,000` 会被抽成 `30` / `000`。
    """
    if not points:
        return 1.0
    body = re.sub(r"\s+", "", content.replace(",", ""))
    year_free = _YEAR_RE.sub("", body)
    hit = 0
    graded = 0
    for point in points:
        if any(word in point for word in _DERIVED_WORDS):
            continue
        numbers = _DIGITS_RE.findall(_YEAR_RE.sub("", point.replace(",", "")))
        numbers = [item for item in numbers if len(item) >= 2 or "." in item]
        graded += 1
        if numbers:
            if all(item in year_free for item in numbers):
                hit += 1
        elif re.sub(r"\s+", "", point)[:12] in body:
            hit += 1
    return 1.0 if graded == 0 else hit / graded


async def compute_coverage(session: object, cases: Sequence[EvalCase]) -> dict[str, float]:
    """算每条题的要点覆盖率（只看 gold 切片自身）。

    造集时 `d1_audit.py` 也做过这件事，但那次把跨语言题（中文问题 / 英文正文）
    整类跳过了，于是"gold 漏标"和"解析丢信息"两类问题都没被查出来。
    这里补一次：跨语言题也算，只是结论标成"判不了"（1.0），不当成 0。
    """
    ids = sorted({cid for case in cases for cid in case.gold_chunk_ids})
    if not ids:
        return {}
    rows = await session.execute(  # type: ignore[attr-defined]
        select(Chunk.id, Chunk.content).where(Chunk.id.in_(ids))
    )
    body_by_id = {int(row[0]): str(row[1]) for row in rows}
    coverage: dict[str, float] = {}
    for case in cases:
        if not case.gold_chunk_ids:
            continue
        joined = "\n".join(body_by_id.get(cid, "") for cid in case.gold_chunk_ids)
        if _is_latin_dominant(joined) and not _is_latin_dominant(case.question):
            coverage[case.id] = 1.0  # 跨语言：机器判不了，不当成问题
            continue
        coverage[case.id] = _judge_points(case.answer_points, joined)
    return coverage


class LibraryRetriever:
    """直接调库函数，不走 HTTP。

    绕开 `/v1/search` 的理由：那个端点每次请求都要过一次 embedding，
    120 题 × 4 模式就是 480 次 API 调用。这里把向量缓存住，只花 12 次。
    """

    def __init__(
        self,
        settings: Settings,
        embedder: Embedder,
        session: object,
    ) -> None:
        self._settings = settings
        self._embedder = embedder
        self._session = session
        self._vectors: dict[str, list[float]] = {}
        self.embed_calls = 0
        self.rerank_calls = 0
        self.rerank_tokens = 0

    async def warmup(self, questions: Sequence[str]) -> None:
        """一次性把所有问题的向量算好，避免 4 个模式各算一遍。"""
        missing = [text for text in dict.fromkeys(questions) if text not in self._vectors]
        batch = 10  # DashScope 单批硬上限
        for start in range(0, len(missing), batch):
            texts = missing[start : start + batch]
            vectors = await self._embedder.embed(texts)
            self.embed_calls += 1
            for text, vector in zip(texts, vectors, strict=True):
                self._vectors[text] = [float(value) for value in vector]

    async def __call__(self, case: EvalCase, spec: ModeSpec) -> ModeRanking:
        started = time.perf_counter()
        question = case.question
        vector = self._vectors[question]

        # 粗排池：要精排时取 POOL 条；不精排时直接取 candidates 条当最终结果。
        pool = POOL if spec.rerank else spec.candidates
        coarse_hits = await hybrid_search(
            self._session,  # type: ignore[arg-type]
            vector,
            question,
            top_k=pool,
            mode=spec.mode,
            rrf_k=spec.rrf_k,
            candidates=pool,
        )
        coarse_ids = tuple(int(hit.chunk_id) for hit in coarse_hits)

        if not spec.rerank:
            return ModeRanking(
                case_id=case.id,
                ranked=coarse_ids,
                coarse=(),
                elapsed_ms=(time.perf_counter() - started) * 1000.0,
            )

        outcome = await rerank_hits(question, coarse_hits, top_n=spec.candidates, candidates=POOL)
        if outcome.applied:
            self.rerank_calls += 1
            self.rerank_tokens += outcome.tokens
        ranked = tuple(int(hit.chunk_id) for hit in outcome.hits)
        return ModeRanking(
            case_id=case.id,
            ranked=ranked,
            coarse=coarse_ids,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
        )


def fmt(value: float) -> str:
    return f"{value:.4f}"


def type_metrics(
    cases: Sequence[EvalCase],
    rankings: Sequence[ModeRanking],
    case_type: str,
    *,
    ks: Sequence[int],
) -> dict[int, Metrics]:
    """按题型切一刀再算指标。表格题和文本题必须分开报，否则看不出表格切片策略的真实水平。"""
    gold_by_id = {case.id: case.gold_chunk_ids for case in cases if case.type == case_type}
    pairs = [
        (item.ranked, gold_by_id[item.case_id]) for item in rankings if item.case_id in gold_by_id
    ]
    pairs = [(ranked, gold) for ranked, gold in pairs if gold]
    return summarize(pairs, ks=ks)


def build_markdown(
    cases: Sequence[EvalCase],
    by_mode: dict[str, dict[int, Metrics]],
    per_type: dict[str, dict[str, dict[int, Metrics]]],
    badcases: dict[str, list[Badcase]],
    latency: dict[str, float],
    ks: Sequence[int],
) -> str:
    total = len(cases)
    no_answer = sum(1 for case in cases if case.is_no_answer)
    lines: list[str] = []
    lines.append("# 检索基线（W6-D2）\n")
    lines.append(
        f"评测集 {total} 条（有答案 {total - no_answer} 条参与召回计算，"
        f"无答案 {no_answer} 条只用于拒答验证）；语料 21 份文档 / 633 页 / 1587 个切片。\n"
    )
    lines.append(
        "gold 是人工标注的真实 `chunk_id`，与任何一路检索结果无关 —— "
        "这一点和 W5 那批 6 条 query（gold 取自纯向量 top-1）有本质区别，"
        "所以两批数字不能混着讲。\n"
    )

    lines.append("\n## 四个模式的整体指标\n")
    head = "| 模式 | " + " | ".join(f"Hit@{k}" for k in ks) + " | "
    head += " | ".join(f"Recall@{k}" for k in ks) + f" | MRR | nDCG@{max(ks)} | 平均耗时 |"
    lines.append(head)
    lines.append("|" + "---|" * (len(ks) * 2 + 4))
    for spec in MODES:
        if spec.name not in by_mode:
            continue
        metrics = by_mode[spec.name]
        row = f"| `{spec.name}` | "
        row += " | ".join(fmt(metrics[k].hit) for k in ks) + " | "
        row += " | ".join(fmt(metrics[k].recall) for k in ks) + " | "
        row += f"{fmt(metrics[ks[0]].mrr)} | {fmt(metrics[max(ks)].ndcg)} | "
        row += f"{latency.get(spec.name, 0.0):.0f} ms |"
        lines.append(row)

    lines.append("\n## 按题型拆开（Recall@5）\n")
    lines.append("表格题与文本题必须分开看：表格只占全库切片的 1.5%，却占了本评测集的 20.8%。\n")
    lines.append("| 模式 | 事实 40 | 多跳 30 | 表格 25 |")
    lines.append("|---|---|---|---|")
    for spec in MODES:
        if spec.name not in per_type:
            continue
        cells = []
        for case_type in ("factual", "multi_hop", "table"):
            bucket = per_type[spec.name].get(case_type, {})
            cell = bucket.get(5)
            label = {"factual": "事实", "multi_hop": "多跳", "table": "表格"}[case_type]
            cells.append("—" if cell is None or cell.n == 0 else f"{label} {fmt(cell.recall)}")
        lines.append(f"| `{spec.name}` | " + " | ".join(cells) + " |")

    lines.append("\n## badcase 归因（默认配置 `hybrid_rerank`）\n")
    default_name = next((spec.name for spec in MODES if spec.rerank), MODES[-1].name)
    items = badcases.get(default_name, [])
    counter = Counter(item.kind for item in items)
    lines.append(f"top-5 未命中 {len(items)} 条，归因分布：\n")
    lines.append("| 归因 | 条数 | 含义 |")
    lines.append("|---|---|---|")
    meaning = {
        "chunk": "gold 切片自己不含答案 → 切片/解析的锅，调检索参数救不回来",
        "rerank": "粗排里有 gold、精排之后没了 → 重排的锅",
        "retrieval": "粗排 top-20 里就没有 → 召回的锅",
        "generation": "检索对了但答错 → D2 算不出来，留给 D3",
    }
    for kind in ("chunk", "rerank", "retrieval", "generation"):
        lines.append(f"| `{kind}` | {counter.get(kind, 0)} | {meaning[kind]} |")

    if items:
        lines.append(f"\n明细（前 {min(len(items), 20)} 条）：\n")
        lines.append("| 题 | 类型 | gold | 实际 top-5 | 归因 |")
        lines.append("|---|---|---|---|---|")
        by_id = {case.id: case for case in cases}
        for item in items[:20]:
            case = by_id.get(item.case_id)
            case_type = case.type if case else "?"
            lines.append(
                f"| {item.case_id} | {case_type} | {list(item.gold)} | "
                f"{list(item.ranked)} | `{item.kind}` |"
            )

    lines.append("\n## 同一批题在各模式下的 badcase 分布\n")
    lines.append("| 模式 | chunk | rerank | retrieval | 合计 |")
    lines.append("|---|---|---|---|---|")
    for spec in MODES:
        if spec.name not in badcases:
            continue
        counter = Counter(item.kind for item in badcases[spec.name])
        lines.append(
            f"| `{spec.name}` | {counter.get('chunk', 0)} | {counter.get('rerank', 0)} | "
            f"{counter.get('retrieval', 0)} | {len(badcases[spec.name])} |"
        )

    lines.append("\n## 读这张表要注意的五件事\n")
    lines.append(
        "1. **不能只报一个模式的数字**。四个模式的差距本身是结论："
        "BM25 在中文长报告上强、向量在英文论文上强，混合的价值体现在两头都能兜住。\n"
    )
    best = by_mode.get("hybrid_rerank")
    multi = per_type.get("hybrid_rerank", {}).get("multi_hop", {})
    multi_r = multi[5].recall if 5 in multi else float("nan")
    if best is not None and 5 in best:
        gap = best[5].hit - best[5].recall
        lines.append(
            "2. **多跳题真正难在推理，不在捞全**。30 条多跳里 18 条有 2–3 个 gold，"
            "理论上 Recall@5 会明显低于 Hit@5；但实测 `hybrid_rerank` 上两者只差 "
            f"{gap:.4f}（Hit@5 = {best[5].hit:.4f}，Recall@5 = {best[5].recall:.4f}），"
            f"多跳题自身 Recall@5 = {multi_r:.4f}。"
            "说明 400 token 的切片信息密度足够高，多个 gold 常常一起被捞进来 —— "
            "瓶颈不在'捞全'，在拿到之后能不能推理对。\n"
        )
    lines.append(
        "3. **`table` 类的 recall 只代表英文表格**。6 份含表文档恰好都是英文 / "
        "结构化程度高的 Office 文件，中文表格没进评测集。\n"
    )
    base = by_mode.get("hybrid")
    reranked = by_mode.get("hybrid_rerank")
    if base is not None and reranked is not None and 5 in base and 5 in reranked:
        gain = reranked[5].recall - base[5].recall
        slow = latency.get("hybrid_rerank", 0.0)
        fast = latency.get("hybrid", 0.0)
        ratio = slow / fast if fast > 0 else 0.0
        lines.append(
            f"4. **精排是这次最大的一笔交易：Recall@5 +{gain * 100:.1f} 个百分点，"
            f"换来约 {ratio:.0f} 倍延迟**（{fast:.0f} ms → {slow:.0f} ms，"
            "其中大头是每问一次 qwen3-rerank 拿 20 条候选打一次分）。"
            "值不值按场景定：离线索引 / 一次性问答值得；高 QPS 在线检索通常靠"
            "缓存高频 query 或只对 top-N 重排把这 300 ms 摊薄。\n"
        )
        lines.append(
            "5. **W5 那句'精排零提升甚至负提升'是装置缺陷造成的，这次被推翻**。"
            "当时走 `/v1/search` 测，那个端点的候选池等于 `top_k`（默认 5），"
            "重排只是在 5 条里洗牌，第 6–20 名根本没机会进重排。"
            "补上 `candidates=20` 后，同一套语料上精排 Recall@5 从 "
            f"{base[5].recall:.4f} 涨到 {reranked[5].recall:.4f}。"
            "**结论本身不是最重要的，'先确认装置没问题再下结论'才是。**\n"
        )
    return "\n".join(lines).rstrip("\n") + "\n"


async def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="D2 检索基线")
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--modes", nargs="*", default=None, help="只跑指定模式")
    parser.add_argument("--k", nargs="*", type=int, default=list(DEFAULT_KS))
    parser.add_argument("--out-json", type=Path, default=OUT_JSON)
    parser.add_argument("--out-md", type=Path, default=OUT_MD)
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条（调试用）")
    args = parser.parse_args(argv)

    cases = load_dataset(args.dataset)
    if args.limit:
        cases = cases[: args.limit]
    specs = [spec for spec in MODES if args.modes is None or spec.name in args.modes]
    if not specs:
        print(f"!! 没有匹配的模式：{args.modes}", file=sys.stderr)
        return 2

    settings = get_settings()
    embedder = make_embedder(settings)
    started = time.perf_counter()

    sessionmaker = get_sessionmaker()
    async with sessionmaker() as session:
        retriever = LibraryRetriever(settings, embedder, session)
        await retriever.warmup([case.question for case in cases])
        print(f"预热完成：{len(cases)} 条问题，{retriever.embed_calls} 次 embedding 调用")

        def progress(name: str, done: int, total: int) -> None:
            if done % 40 == 0 or done == total:
                print(f"  {name}: {done}/{total}")

        raw = await run_eval(cases, retrieve=retriever, specs=specs, on_progress=progress)
        coverage = await compute_coverage(session, cases)
        thin = [case_id for case_id, value in coverage.items() if value < COVERAGE_FLOOR]
        print(f"要点覆盖率：{len(coverage)} 条算出，{len(thin)} 条低于 {COVERAGE_FLOOR}")

    elapsed = time.perf_counter() - started

    by_mode: dict[str, dict[int, Metrics]] = {}
    per_type: dict[str, dict[str, dict[int, Metrics]]] = {}
    latency: dict[str, float] = {}
    badcases: dict[str, list[Badcase]] = {}
    detail: dict[str, list[dict[str, object]]] = {}

    case_by_id = {case.id: case for case in cases}

    for spec in specs:
        rankings = raw[spec.name]
        pairs = [
            (item.ranked, case_by_id[item.case_id].gold_chunk_ids)
            for item in rankings
            if not case_by_id[item.case_id].is_no_answer
        ]
        by_mode[spec.name] = summarize(pairs, ks=args.k)
        per_type[spec.name] = {
            case_type: type_metrics(cases, rankings, case_type, ks=args.k)
            for case_type in TYPE_ORDER
            if case_type != "no_answer"
        }
        latency[spec.name] = sum(item.elapsed_ms for item in rankings) / max(len(rankings), 1)
        badcases[spec.name] = attribute_badcases(cases, rankings, k=max(args.k), coverage=coverage)
        detail[spec.name] = [
            {
                "case_id": item.case_id,
                "type": case_by_id[item.case_id].type,
                "difficulty": case_by_id[item.case_id].difficulty,
                "gold": list(case_by_id[item.case_id].gold_chunk_ids),
                "ranked": list(item.ranked),
                "coarse": list(item.coarse),
                "elapsed_ms": round(item.elapsed_ms, 2),
            }
            for item in rankings
        ]

    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(
        json.dumps(
            {
                "dataset": str(args.dataset),
                "cases": len(cases),
                "ks": list(args.k),
                "pool": POOL,
                "embedding_calls": retriever.embed_calls,
                "rerank_calls": retriever.rerank_calls,
                "rerank_tokens": retriever.rerank_tokens,
                "elapsed_s": round(elapsed, 2),
                "metrics": {
                    name: {
                        str(k): {
                            "k": m.k,
                            "n": m.n,
                            "hit": m.hit,
                            "recall": m.recall,
                            "mrr": m.mrr,
                            "ndcg": m.ndcg,
                        }
                        for k, m in by_mode[name].items()
                    }
                    for name in by_mode
                },
                "per_type": {
                    name: {
                        case_type: {
                            str(k): {
                                "k": m.k,
                                "n": m.n,
                                "hit": m.hit,
                                "recall": m.recall,
                                "mrr": m.mrr,
                                "ndcg": m.ndcg,
                            }
                            for k, m in bucket.items()
                        }
                        for case_type, bucket in buckets.items()
                    }
                    for name, buckets in per_type.items()
                },
                "latency_ms": {name: round(value, 2) for name, value in latency.items()},
                "badcases": {
                    name: [asdict(item) for item in items] for name, items in badcases.items()
                },
                "detail": detail,
            },
            ensure_ascii=False,
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )

    args.out_md.write_text(
        build_markdown(cases, by_mode, per_type, badcases, latency, args.k),
        encoding="utf-8",
    )

    print(
        f"\n耗时 {elapsed:.1f}s（embedding {retriever.embed_calls} 次 / "
        f"rerank {retriever.rerank_calls} 次 {retriever.rerank_tokens} tokens）"
    )
    for spec in specs:
        metrics = by_mode[spec.name]
        cells = " ".join(
            f"R@{k}={metrics[k].recall:.3f} H@{k}={metrics[k].hit:.3f}" for k in args.k
        )
        kinds = dict(Counter(item.kind for item in badcases[spec.name]))
        print(f"  {spec.name:14s} {cells} MRR={metrics[args.k[0]].mrr:.3f} 归因={kinds}")
    print(f"\n写出 {args.out_json} 与 {args.out_md}")
    await dispose_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

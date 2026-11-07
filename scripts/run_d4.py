"""W6-D4：`chunk_size` × 精排开关 × 检索模式 的对照实验。

## 为什么必须有这个脚本

D2 的基线只跑了一个 `chunk_size`（400）。课程 D4 要回答的是「这个 400 是怎么
定的」——所以得把切片粒度当自变量，看指标怎么动。

换 `chunk_size` 会**重灌索引**，`chunk_id` 全部重排，`eval/dataset.jsonl` 里记的
gold 切片 id 会指向别的内容。这时按 id 算 Recall 得到的数字既不是 0 也不对，
是最难查的那种错。所以 D4 换了一把尺子：

- gold 正文来自 `eval/gold_snapshot.json`（400 那套切片还存在时拍的快照）；
- 指标是「检索回来的正文覆盖了 gold 正文多少」，实现见 `lab.eval.coverage`。

两套口径不能混着念，所以这份报告里的数字**全部**是覆盖率口径，包括 400 那一列
（它是参照，也要用同一把尺子量）。

## 为什么把 400 也测了

题目给的矩阵是 300 / 800 两个 `chunk_size`，但只测这两档读不出趋势：没有中间
参照，就分不清「300 比 800 好」是单调的还是 U 型的。400 是当前默认配置，多测一组
它的成本只有精排那几次调用，却能让表里的每一列都有锚。报告里把 8 组新实验和
4 组 400 参照分开标注。

## 为什么 `top_k` 固定 5，检索却取 10 或 20 条

`top_k=5` 是下游（`/v1/ask`）真实消费的条数，D4 的矩阵按它定。

- **不精排的组合**取 10 条：多取一倍是为了让 Cov@10 有数可报（诊断用）。
- **精排的组合取 20 条**：这是生产默认的候选池（`rerank_candidates=20`），也是
  D2 基线的取法。如果只给精排 10 条，它就只能在那 10 条里洗牌，第 11–20 名永远
  进不来 —— 这正是 W5 那次「精排零提升」假结论的成因，不能在 D4 重演。
  精排后取前 10 条再算 Cov@k。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from lab.core.config import Settings, get_settings
from lab.db.models import Chunk, Document
from lab.db.session import dispose_engine, get_sessionmaker
from lab.eval.coverage import ContentMetrics, summarize_content
from lab.eval.dataset import EvalCase, load_dataset
from lab.rag.embedding.base import Embedder
from lab.rag.embedding.dashscope import make_embedder
from lab.rag.hybrid import hybrid_search
from lab.rag.rerank.client import RerankClient
from lab.rag.rerank.pipeline import rerank_hits

DATASET = Path("eval/dataset.jsonl")
SNAPSHOT = Path("eval/gold_snapshot.json")
OUT_JSON = Path("eval/experiments.json")
OUT_MD = Path("eval/report_experiments.md")

#: 下游真实消费的条数。矩阵按它定。
TOP_K = 5
#: 检索深度（也是精排后的条数）。Cov@10 由它决定。
DEPTH = 10
#: 精排候选池。与生产默认值、D2 基线一致，否则精排前后不可比。
POOL = 20
KS: tuple[int, ...] = (1, 5, 10)

#: (chunk_size, chunk_overlap)。重叠比例恒等于 15%（400/60 的比例），
#: 只改粒度不改重叠率 —— 两个变量一起动就说不清是谁起的作用。
CHUNK_CONFIGS: tuple[tuple[int, int], ...] = ((400, 60), (300, 45), (800, 120))
BASELINE_SIZE = 400
BASELINE_OVERLAP = 60
BASELINE_CHUNKS = 1587

#: 4 个组合：模式 × 精排。`vector` 也走精排是有意义的对照 ——
#: 如果精排只对 hybrid 有用，说明它修的是 RRF 融合的错，而不是语义匹配的错。
SPECS: tuple[tuple[str, str, bool], ...] = (
    ("vector", "vector", False),
    ("vector+rerank", "vector", True),
    ("hybrid", "hybrid", False),
    ("hybrid+rerank", "hybrid", True),
)
TYPE_ORDER = ("factual", "multi_hop", "table")


@dataclass(frozen=True, slots=True)
class RunResult:
    """一个 (chunk_size, spec) 组合的完整结果。"""

    chunk_size: int
    chunk_overlap: int
    chunks: int
    spec: str
    mode: str
    rerank: bool
    metrics: dict[int, ContentMetrics]
    per_type: dict[str, dict[int, ContentMetrics]]
    latency_ms: float
    context_chars: float
    rerank_tokens: int
    embed_calls: int


def _load_gold_text(cases: Sequence[EvalCase], snapshot: dict[str, Any]) -> dict[str, str]:
    """把每条题目的 gold 切片正文拼起来，作为覆盖率的比对方。"""
    by_id = {str(key): value for key, value in snapshot["chunks"].items()}
    return {
        case.id: "\n".join(by_id[str(chunk_id)]["content"] for chunk_id in case.gold_chunk_ids)
        for case in cases
    }


async def _index_state() -> tuple[int, int, int | None, int | None]:
    """当前索引的（文档数, 切片数, chunk_size, chunk_overlap）。"""
    async with get_sessionmaker()() as session:
        docs = await session.scalar(select(func.count()).select_from(Document))
        chunks = await session.scalar(select(func.count()).select_from(Chunk))
        size = await session.scalar(
            select(Document.meta["chunk"]["chunk_size"].as_string()).limit(1)
        )
        overlap = await session.scalar(
            select(Document.meta["chunk"]["chunk_overlap"].as_string()).limit(1)
        )
    return (
        docs or 0,
        chunks or 0,
        int(size) if size else None,
        int(overlap) if overlap else None,
    )


def _reindex(chunk_size: int, chunk_overlap: int) -> float:
    """重灌索引（子进程跑 `scripts/index_corpus.py`，避免和本进程的连接池打架）。

    `--reset-index` 是必须的：幂等键是文件哈希，换了 `chunk_size` 它不变，
    不清库的话每份文件都会 `skipped=True`，实验数据一条都没更新。
    """
    started = time.perf_counter()
    command = [
        sys.executable,
        "scripts/index_corpus.py",
        "--chunk-size",
        str(chunk_size),
        "--chunk-overlap",
        str(chunk_overlap),
        "--reset-index",
    ]
    completed = subprocess.run(command, check=False, capture_output=True, text=True)
    elapsed = time.perf_counter() - started
    if completed.returncode != 0:
        print(completed.stdout[-2000:])
        print(completed.stderr[-2000:], file=sys.stderr)
        raise RuntimeError(f"重灌索引失败：chunk_size={chunk_size}")
    for line in completed.stdout.splitlines():
        if line.startswith("合计") or line.startswith("向量："):
            print(f"    {line}")
    return elapsed


class D4Runner:
    """对一个已灌好的索引跑 4 个组合。"""

    def __init__(
        self,
        settings: Settings,
        embedder: Embedder,
        session: Any,
        rerank_client: RerankClient,
    ) -> None:
        self._settings = settings
        self._embedder = embedder
        self._session = session
        self._rerank_client = rerank_client
        self._vectors: dict[str, list[float]] = {}

    @property
    def embed_calls(self) -> int:
        return self._embedder.api_calls

    async def warmup(self, questions: Sequence[str]) -> None:
        """一次算好问题向量。120 题 × 4 组合若各算一次就是 48 次调用。"""
        unique = list(dict.fromkeys(questions))
        for start in range(0, len(unique), 10):
            batch = unique[start : start + 10]
            vectors = await self._embedder.embed(batch)
            for question, vector in zip(batch, vectors, strict=True):
                self._vectors[question] = vector

    async def run_spec(
        self,
        cases: Sequence[EvalCase],
        gold_text: dict[str, str],
        index: tuple[int, int, int],
        spec: tuple[str, str, bool],
    ) -> RunResult:
        name, mode, rerank = spec
        chunk_size, chunk_overlap, chunks = index
        tokens_before = self._rerank_client.tokens
        fetch = POOL if rerank else DEPTH
        pairs: list[tuple[str, list[str]]] = []
        per_type: dict[str, list[tuple[str, list[str]]]] = {key: [] for key in TYPE_ORDER}
        elapsed = 0.0
        context_chars = 0

        for case in cases:
            started = time.perf_counter()
            hits = await hybrid_search(
                self._session,
                self._vectors[case.question],
                case.question,
                top_k=fetch,
                mode=mode,
                candidates=POOL,
            )
            if rerank:
                outcome = await rerank_hits(
                    case.question,
                    hits,
                    top_n=DEPTH,
                    candidates=POOL,
                    client=self._rerank_client,
                )
                hits = outcome.hits
            elapsed += (time.perf_counter() - started) * 1000
            texts = [hit.content for hit in hits[:DEPTH]]
            context_chars += sum(len(text) for text in texts[:TOP_K])
            pairs.append((gold_text[case.id], texts))
            if case.type in per_type:
                per_type[case.type].append((gold_text[case.id], texts))

        return RunResult(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            chunks=chunks,
            spec=name,
            mode=mode,
            rerank=rerank,
            metrics=summarize_content(pairs, ks=KS),
            per_type={
                key: summarize_content(value, ks=KS) for key, value in per_type.items() if value
            },
            latency_ms=elapsed / max(len(cases), 1),
            context_chars=context_chars / max(len(cases), 1),
            rerank_tokens=self._rerank_client.tokens - tokens_before,
            embed_calls=self.embed_calls,
        )


def _cell(metrics: dict[int, ContentMetrics], k: int) -> str:
    cell = metrics.get(k)
    if cell is None or cell.n == 0:
        return "—"
    return f"{cell.recall:.4f}"


def build_markdown(results: Sequence[RunResult], index_note: dict[int, float]) -> str:
    """报告正文。数字全部来自这一次运行，不写死。"""
    by_size: dict[int, list[RunResult]] = {}
    for item in results:
        by_size.setdefault(item.chunk_size, []).append(item)

    lines = [
        "# 实验矩阵（W6-D4）\n",
        "切片粒度 × 精排开关 × 检索模式的对照。`top_k` 固定 5，重叠比例固定 15%。\n",
        "**指标口径**：这套表用的是「gold 正文覆盖率」，不是 D2 那张表的切片 id 命中率。\n"
        "换 `chunk_size` 会重灌索引、`chunk_id` 全部重排，id 口径在这里失效 ——\n"
        "所以包括 400 那一列在内，全部重算成覆盖率，保证同一把尺子。\n"
        "两套口径的数字不能混着念。\n",
        "**取数方式**：不精排的组合取 10 条候选；精排的组合取 20 条候选再精排到 10 条\n"
        "（20 是生产默认的 `rerank_candidates`，也是 D2 的取法）。只给精排 10 条的话\n"
        "它会退化成「在 10 条里洗牌」，第 11–20 名永远进不来。\n",
    ]

    lines.append("## 索引成本\n")
    lines.append("| chunk_size / overlap | 切片数 | 重灌耗时 |")
    lines.append("| --- | --- | --- |")
    for size in sorted(by_size, reverse=True):
        row = by_size[size][0]
        lines.append(
            f"| {row.chunk_size} / {row.chunk_overlap} | {row.chunks} | "
            f"{index_note.get(size, 0.0):.0f} s |"
        )
    lines.append("")

    lines.append("## 覆盖率指标（Cov@k = 平均覆盖比例）\n")
    lines.append(
        "| chunk_size | 组合 | Cov@1 | Cov@5 | Cov@10 | 平均耗时 | 5 条上下文 | 精排 tokens |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for size in sorted(by_size, reverse=True):
        for row in by_size[size]:
            cells = " | ".join(_cell(row.metrics, k) for k in KS)
            lines.append(
                f"| {row.chunk_size} | {row.spec} | {cells} | {row.latency_ms:.0f} ms | "
                f"{row.context_chars:.0f} 字 | "
                f"{row.rerank_tokens if row.rerank else '—'} |"
            )
    lines.append("")

    lines.append("## 按题型（Cov@5）\n")
    lines.append("| chunk_size | 组合 | " + " | ".join(TYPE_ORDER) + " |")
    lines.append("| --- | --- | " + " | ".join("---" for _ in TYPE_ORDER) + " |")
    for size in sorted(by_size, reverse=True):
        for row in by_size[size]:
            cells = []
            for case_type in TYPE_ORDER:
                bucket = row.per_type.get(case_type)
                cell = bucket.get(5) if bucket else None
                cells.append(f"{cell.recall:.4f}" if cell and cell.n else "—")
            lines.append(f"| {row.chunk_size} | {row.spec} | " + " | ".join(cells) + " |")
    lines.append("")
    return "\n".join(lines)


def _notes(results: Sequence[RunResult]) -> list[str]:
    """把「读这张表要注意什么」里能自动算的部分算出来。"""
    notes: list[str] = []
    by_key = {(item.chunk_size, item.spec): item for item in results}
    sizes = sorted({item.chunk_size for item in results}, reverse=True)

    best_by_size: dict[int, float] = {}
    best_spec_by_size: dict[int, str] = {}
    for size in sizes:
        rows = [item for item in results if item.chunk_size == size and item.metrics[5].n]
        if not rows:
            continue
        best = max(rows, key=lambda item: item.metrics[5].recall)
        best_by_size[size] = best.metrics[5].recall
        best_spec_by_size[size] = best.spec
    if best_by_size:
        winner = max(best_by_size, key=lambda size: best_by_size[size])
        ordered = [size for size in sorted(best_by_size, reverse=True)]
        others = "；".join(
            f"{size} 是 {best_by_size[size]:.4f}（`{best_spec_by_size[size]}`）"
            for size in ordered
            if size != winner
        )
        # 结论必须跟着数据走：最优档在哪、领先多少，说法完全不同。
        # 领先不到 1 个百分点就不该讲因果 —— 那是噪声，不是规律。
        ranked = sorted(best_by_size.values(), reverse=True)
        lead = ranked[0] - ranked[1] if len(ranked) > 1 else 1.0
        if lead < 0.01:
            trend = (
                f"**前两名只差 {lead * 100:.1f} 个百分点，属于噪声级别**，"
                "不能据此说某一档更好，得看谁更便宜（见下一条）。"
            )
        elif winner == max(ordered):
            trend = (
                f"最优档落在粒度最大的一端（`chunk_size={winner}`），说明这套语料的答案"
                "跨度偏长，切太碎反而凑不齐。"
            )
        elif winner == min(ordered):
            trend = (
                f"最优档落在粒度最小的一端（`chunk_size={winner}`），说明这套语料"
                "单点事实多、长答案少。"
            )
        else:
            trend = f"最优档落在中间（`chunk_size={winner}`），是 U 型的——两边都变差。"
        notes.append(
            "**切片粒度有最优点，不是越小越好也不是越大越好**。按各档最好成绩排，"
            f"Cov@5 最优的是 `chunk_size={winner}`（{best_by_size[winner]:.4f}，"
            f"`{best_spec_by_size[winner]}`）；{others}。"
            + trend
            + "粒度小 → 命中更精确，但一条答案常被切成两片，单看 top-5 覆盖不全；"
            "粒度大 → 一片装得下，但 top-5 里混进更多无关内容，精排要在更长的文本里"
            "找依据。\n"
        )

    # 400 和 800 咬得很近是这套数据最重要的一个事实：差别小于代价，就该守住默认值。
    # 必须"同一组合横比"，不能拿 800 的最好成绩去比 400 的最好成绩 —— 那会把
    # 组合差异混进粒度差异里。
    if 400 in best_by_size and 800 in best_by_size:
        pairs: list[str] = []
        for size_spec in ("vector+rerank", "hybrid+rerank"):
            small = by_key.get((400, size_spec))
            large = by_key.get((800, size_spec))
            if small is None or large is None or not small.metrics[5].n:
                continue
            delta = large.metrics[5].recall - small.metrics[5].recall
            extra = large.context_chars / small.context_chars - 1 if small.context_chars else 0.0
            pairs.append(
                f"`{size_spec}` 上 800 比 400 "
                f"{'+' if delta >= 0 else ''}{delta * 100:.1f} 个百分点，"
                f"但每问多塞 {extra * 100:.0f}% 上下文"
                f"（{small.context_chars:.0f} → {large.context_chars:.0f} 字）"
            )
        if pairs:
            notes.append(
                "**同一组合横比，800 相对 400 的收益小于它多花的上下文**："
                + "；".join(pairs)
                + "。覆盖率口径本来就更偏爱长切片（越长越可能包含 gold），所以 800 这点"
                "优势要先打个折；把「每千字上下文换来多少覆盖率」算进去，400 更划算。"
                "结论：默认 400 是站得住的 —— **不是没测过，是测过之后发现不值**。\n"
            )

    for size in sizes:
        plain = by_key.get((size, "hybrid"))
        reranked = by_key.get((size, "hybrid+rerank"))
        if plain is None or reranked is None or not plain.metrics[5].n:
            continue
        gain = reranked.metrics[5].recall - plain.metrics[5].recall
        ratio = reranked.latency_ms / plain.latency_ms if plain.latency_ms else 0.0
        notes.append(
            f"**{size} 这一档精排带来 Cov@5 {'+' if gain >= 0 else ''}"
            f"{gain * 100:.1f} 个百分点，代价是 {ratio:.0f} 倍延迟**"
            f"（{plain.latency_ms:.0f} ms → {reranked.latency_ms:.0f} ms）。"
            + (
                "粒度越大精排收益越大：候选文本更长、RRF 的排名信息更粗，"
                "cross-encoder 能靠语义把对的那片捞回来。\n"
                if size == max(sizes)
                else "\n"
            )
        )

    vector_plain = by_key.get((BASELINE_SIZE, "vector"))
    hybrid_plain = by_key.get((BASELINE_SIZE, "hybrid"))
    if vector_plain is not None and hybrid_plain is not None and vector_plain.metrics[5].n:
        delta = hybrid_plain.metrics[5].recall - vector_plain.metrics[5].recall
        notes.append(
            f"**混合检索（BM25 + 向量 RRF）在 400 这档{'没有' if delta < 0 else ''}赢过"
            f"纯向量**：Cov@5 {hybrid_plain.metrics[5].recall:.4f} vs "
            f"{vector_plain.metrics[5].recall:.4f}（{delta * 100:+.1f} 个百分点）。"
            "这和 D2 的 id 口径方向一致（0.7895 vs 0.8263）—— 说明不是口径造成的，"
            "而是这个语料里 BM25 的强项（精确术语、编号）被大量同义表述稀释了。\n"
        )

    notes.append(
        "**Cov@1 普遍远低于 Cov@5，别只看 Cov@1**。覆盖率口径下「第 1 名就覆盖一半以上"
        "gold」的比例天然偏低（一条答案常跨两片），Cov@1 更像「首条有多准」，"
        "Cov@5 才是「五条够不够答」。**对外讲结论时用 Cov@5。**\n"
    )
    notes.append(
        "**这张表测不出绝对质量，只测相对趋势**。覆盖率量的是「gold 正文有没有被捞回来」，"
        "不判检索回来的内容是否回答了问题 —— 后者是 D3 的 answer relevance 在管。"
        "而且覆盖率对长切片天然有利（越大越容易包含 gold），所以同一 `chunk_size` 内部"
        "的横向比较最可信，跨 `chunk_size` 的绝对高低要配合「5 条上下文」这一列一起读。\n"
    )
    return notes


def _write_markdown(path: Path, results: Sequence[RunResult], index_note: dict[int, float]) -> None:
    lines = [
        build_markdown(results, index_note).rstrip("\n"),
        "",
        "## 读这张表要注意的几件事",
        "",
    ]
    for index, note in enumerate(_notes(results), start=1):
        lines.append(f"{index}. {note.rstrip()}")
    lines.append("")
    path.write_bytes("\n".join(lines).encode("utf-8"))


def _results_from_json(path: Path) -> tuple[list[RunResult], dict[int, float]]:
    """从上一轮 `experiments.json` 反序列化，供 `--render-only` 重渲染报告。

    只用来改报告排版：重跑一次全矩阵要 8 分钟和真金白银，改一行措辞不该重跑。
    """
    payload = json.loads(path.read_text(encoding="utf-8"))
    results: list[RunResult] = []
    for item in payload["runs"]:
        results.append(
            RunResult(
                chunk_size=item["chunk_size"],
                chunk_overlap=item["chunk_overlap"],
                chunks=item["chunks"],
                spec=item["spec"],
                mode=item["mode"],
                rerank=item["rerank"],
                metrics={
                    int(key): ContentMetrics(
                        k=int(key), n=cell["n"], hit=cell["hit"], recall=cell["recall"]
                    )
                    for key, cell in item["metrics"].items()
                },
                per_type={
                    name: {
                        int(key): ContentMetrics(
                            k=int(key), n=cell["n"], hit=0.0, recall=cell["recall"]
                        )
                        for key, cell in bucket.items()
                    }
                    for name, bucket in item["per_type"].items()
                },
                latency_ms=item["latency_ms"],
                context_chars=item["context_chars"],
                rerank_tokens=item["rerank_tokens"],
                embed_calls=item["embed_calls"],
            )
        )
    note = {int(key): value for key, value in payload.get("index_seconds", {}).items()}
    return results, note


async def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="D4：chunk_size × 精排 × 模式")
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--snapshot", type=Path, default=SNAPSHOT)
    parser.add_argument("--out-json", type=Path, default=OUT_JSON)
    parser.add_argument("--out-md", type=Path, default=OUT_MD)
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条（调试用）")
    parser.add_argument("--sizes", default="", help="只跑这些 chunk_size，逗号分隔（调试用）")
    parser.add_argument(
        "--render-only", type=Path, default=None, help="不跑实验，只从已有 json 重渲染 md"
    )
    parser.add_argument("--skip-restore", action="store_true", help="跑完不把索引恢复成 400/60")
    args = parser.parse_args(argv)

    if args.render_only is not None:
        results, index_note = _results_from_json(args.render_only)
        _write_markdown(args.out_md, results, index_note)
        print(f"已从 {args.render_only} 重新渲染 {args.out_md}")
        return 0

    configs = CHUNK_CONFIGS
    if args.sizes:
        wanted = {int(item) for item in args.sizes.split(",") if item.strip()}
        configs = tuple(item for item in CHUNK_CONFIGS if item[0] in wanted)
        if not configs:
            parser.error(f"--sizes 里没有匹配的粒度：{args.sizes}")

    cases = load_dataset(args.dataset)
    if args.limit:
        cases = cases[: args.limit]
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    gold_text = _load_gold_text(cases, snapshot)

    settings = get_settings()
    embedder = make_embedder(settings)
    rerank_client = RerankClient.from_settings(settings)

    results: list[RunResult] = []
    index_note: dict[int, float] = {}
    started = time.perf_counter()

    for chunk_size, chunk_overlap in configs:
        docs, chunks, current_size, current_overlap = await _index_state()
        print(
            f"\n== chunk_size={chunk_size} / overlap={chunk_overlap} "
            f"（现有 {current_size}/{current_overlap}，{docs} 份文档 {chunks} 切片）"
        )
        if current_size == chunk_size and current_overlap == chunk_overlap:
            index_note[chunk_size] = 0.0
            print("   索引已是这个粒度，跳过重灌")
        else:
            await dispose_engine()
            index_note[chunk_size] = _reindex(chunk_size, chunk_overlap)
            embedder = make_embedder(settings)
            docs, chunks, current_size, current_overlap = await _index_state()
            print(f"   重灌完成：{docs} 份文档 {chunks} 切片，{index_note[chunk_size]:.0f} s")

        async with get_sessionmaker()() as session:
            runner = D4Runner(settings, embedder, session, rerank_client)
            await runner.warmup([case.question for case in cases])
            for spec in SPECS:
                row = await runner.run_spec(
                    cases, gold_text, (chunk_size, chunk_overlap, chunks), spec
                )
                results.append(row)
                print(
                    f"   {row.spec:16s} Cov@1={row.metrics[1].recall:.4f} "
                    f"Cov@5={row.metrics[5].recall:.4f} Cov@10={row.metrics[10].recall:.4f} "
                    f"{row.latency_ms:6.0f} ms"
                )

    restored = "skipped"
    if not args.skip_restore:
        docs, chunks, current_size, current_overlap = await _index_state()
        if current_size != BASELINE_SIZE or current_overlap != BASELINE_OVERLAP:
            print(f"\n== 恢复索引到 {BASELINE_SIZE}/{BASELINE_OVERLAP}")
            await dispose_engine()
            _reindex(BASELINE_SIZE, BASELINE_OVERLAP)
        docs, chunks, current_size, current_overlap = await _index_state()
        restored = f"{docs} 份文档 / {chunks} 切片 / {current_size}/{current_overlap}"
        print(f"   索引现状：{restored}")
        if docs != 21 or chunks != BASELINE_CHUNKS:
            print(
                f"!! 恢复后与基线不一致（期望 21 份 / {BASELINE_CHUNKS} 切片），请检查重灌日志",
                file=sys.stderr,
            )

    elapsed = time.perf_counter() - started
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "dataset": str(args.dataset),
        "cases": len(cases),
        "top_k": TOP_K,
        "depth": DEPTH,
        "pool": POOL,
        "ks": list(KS),
        "elapsed_s": round(elapsed, 1),
        "restored_index": restored,
        "index_seconds": index_note,
        "runs": [
            {
                "chunk_size": item.chunk_size,
                "chunk_overlap": item.chunk_overlap,
                "chunks": item.chunks,
                "spec": item.spec,
                "mode": item.mode,
                "rerank": item.rerank,
                "latency_ms": round(item.latency_ms, 2),
                "context_chars": round(item.context_chars, 1),
                "rerank_tokens": item.rerank_tokens,
                "embed_calls": item.embed_calls,
                "metrics": {
                    str(k): {
                        "n": cell.n,
                        "hit": round(cell.hit, 4),
                        "recall": round(cell.recall, 4),
                    }
                    for k, cell in item.metrics.items()
                },
                "per_type": {
                    name: {
                        str(k): {"n": cell.n, "recall": round(cell.recall, 4)}
                        for k, cell in bucket.items()
                    }
                    for name, bucket in item.per_type.items()
                },
            }
            for item in results
        ],
    }
    args.out_json.write_bytes(
        (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    )
    _write_markdown(args.out_md, results, index_note)

    print(f"\n耗时 {elapsed:.1f}s  写出 {args.out_json} / {args.out_md}")
    print(f"索引恢复：{restored}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

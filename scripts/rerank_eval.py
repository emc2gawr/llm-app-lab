"""W5-D3 对照实验：纯向量 / 混合 / 混合 + 精排，三列并排。

gold 与 M2 同源（W4 `eval_api.json` 里纯向量的 top-1），所以 **vector 那列的
page@1 按定义就是满分**，不能当"向量最好"的证据；这张表要读的是：

- 精排有没有把"gold 页"从第 4、5 名提到第 1 名（看 rerank 列的 MRR）；
- 精排改了多少顺序（`overlap`：重排后 top5 仍属于原 top5 的比例）；
- 代价：多花多少毫秒、多少 token。

真正的 A/B 结论要等 W6 的 120 条标注集（gold 与任何一路无关）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path
from typing import Any

from lab.core.config import get_settings
from lab.db.session import dispose_engine, get_sessionmaker
from lab.rag.embedding.dashscope import make_embedder
from lab.rag.hybrid import DEFAULT_RRF_K, hybrid_search
from lab.rag.rerank.pipeline import DEFAULT_CANDIDATES, RerankOutcome, rerank_hits
from lab.rag.search import SearchHit, search_chunks

QUERIES = [
    "央行怎么看待流动性投放",
    "注意力机制解决了什么问题",
    "怎么做稠密段落检索",
    "住房公积金的缴存比例怎么定",
    "how to improve retrieval recall",
    "为什么要做数据要素市场化配置",
]

GOLD_PATH = Path("/mnt/e/learn/_w4_stage/M09/data/eval_api.json")
OUT_PATH = Path("/mnt/e/learn/_w5_stage/data/eval_rerank.json")


def _gold_from(path: Path) -> dict[str, tuple[str, int]]:
    payload: Any = json.loads(path.read_text(encoding="utf-8"))
    items = payload if isinstance(payload, list) else payload.get("results", [])
    gold: dict[str, tuple[str, int]] = {}
    for item in items:
        hits = item.get("hits") or []
        if hits:
            gold[item["query"]] = (hits[0]["filename"], int(hits[0]["page"]))
    return gold


def _key(hit: Any) -> tuple[str, int]:
    return (hit.filename, hit.page)


def _metrics(rows: list[tuple[str, int]], gold: tuple[str, int] | None) -> tuple[int, float]:
    """返回 (top-1 是否命中, 名次倒数)。"""
    if gold is None or not rows:
        return 0, 0.0
    top = 1 if rows[0] == gold else 0
    for rank, page in enumerate(rows, start=1):
        if page == gold:
            return top, 1.0 / rank
    return top, 0.0


async def _run(gold_path: Path, top_k: int, rrf_k: int, candidates: int, skip_rerank: bool) -> int:
    gold = _gold_from(gold_path)
    settings = get_settings()
    embedder = make_embedder(settings)
    sessionmaker = get_sessionmaker()

    rows: dict[str, list[dict[str, Any]]] = {"vector": [], "hybrid": [], "rerank": []}
    embed_ms: list[float] = []
    search_ms: dict[str, list[float]] = {"vector": [], "hybrid": [], "rerank": []}
    rerank_ms: list[float] = []
    rerank_tokens = 0
    overlaps: list[float] = []

    async with sessionmaker() as session:
        for query in QUERIES:
            started = time.perf_counter()
            vectors = await embedder.embed([query])
            embed_ms.append((time.perf_counter() - started) * 1000)
            vector = vectors[0]

            t0 = time.perf_counter()
            vector_hits: list[SearchHit] = await search_chunks(session, vector, top_k=top_k)
            vector_ms = (time.perf_counter() - t0) * 1000
            search_ms["vector"].append(vector_ms)

            t0 = time.perf_counter()
            pool = await hybrid_search(
                session, vector, query, top_k=candidates, mode="hybrid", rrf_k=rrf_k
            )
            hybrid_ms = (time.perf_counter() - t0) * 1000
            search_ms["hybrid"].append(hybrid_ms)
            hybrid_top = pool[:top_k]

            outcome: RerankOutcome[Any] | None = None
            if not skip_rerank:
                outcome = await rerank_hits(query, pool, top_n=top_k, candidates=candidates)
            reranked = hybrid_top if outcome is None else outcome.hits
            search_ms["rerank"].append(
                hybrid_ms + (outcome.took_ms if outcome is not None else 0.0)
            )

            for name, hits in (
                ("vector", vector_hits),
                ("hybrid", hybrid_top),
                ("rerank", reranked),
            ):
                hit_pages = [_key(hit) for hit in hits]
                top1, rr = _metrics(hit_pages, gold.get(query))
                rows[name].append(
                    {
                        "query": query,
                        "top1": top1,
                        "rr": rr,
                        "pages": [f"{name_}/{page}" for name_, page in hit_pages],
                    }
                )

            if outcome is not None:
                rerank_ms.append(outcome.took_ms)
                rerank_tokens += outcome.tokens
                overlaps.append(outcome.overlap)

            print(f"\n■ {query}")
            labels = (
                ("vector", vector_ms, [(hit.filename, hit.page) for hit in vector_hits]),
                ("hybrid", hybrid_ms, [(hit.filename, hit.page) for hit in hybrid_top]),
                (
                    "rerank",
                    outcome.took_ms if outcome is not None else 0.0,
                    [(hit.filename, hit.page) for hit in reranked],
                ),
            )
            for name, ms, pages in labels:
                head = pages[0] if pages else ("（无命中）", 0)
                extra = ""
                if name == "rerank" and outcome is not None:
                    extra = (
                        f" 精排={'on' if outcome.applied else 'off'}"
                        f" 重合={outcome.overlap:.0%} tok={outcome.tokens}"
                    )
                print(f"  {name:<7} {str(head[0])[:40]:<40} p{head[1]:<3} {ms:>7.1f}ms{extra}")

    print("\n| 阶段 | page@1 | MRR | 平均检索 ms |")
    print("| --- | --- | --- | --- |")
    summary: dict[str, Any] = {}
    for name in ("vector", "hybrid", "rerank"):
        items = rows[name]
        top1 = sum(item["top1"] for item in items)
        mrr = statistics.fmean(item["rr"] for item in items) if items else 0.0
        summary[name] = {"page_at_1": top1, "mrr": round(mrr, 3), "runs": items}
        avg = statistics.fmean(search_ms[name]) if search_ms[name] else 0.0
        summary[name]["avg_ms"] = round(avg, 1)
        print(f"| {name} | {top1}/{len(items)} | {mrr:.3f} | {avg:.1f} |")

    print(
        f"\nembedding 平均 {statistics.fmean(embed_ms):.1f} ms（{len(embed_ms)} 次）；"
        f"精排平均 {statistics.fmean(rerank_ms) if rerank_ms else 0:.1f} ms、"
        f"合计 {rerank_tokens} tokens；重排重合率均值 "
        f"{statistics.fmean(overlaps) * 100 if overlaps else 0:.0f}%"
    )

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "top_k": top_k,
        "rrf_k": rrf_k,
        "candidates": candidates,
        "rerank_model": settings.rerank_model,
        "summary": summary,
        "rerank": {
            "avg_ms": round(statistics.fmean(rerank_ms), 1) if rerank_ms else 0.0,
            "tokens": rerank_tokens,
            "avg_overlap": round(statistics.fmean(overlaps), 4) if overlaps else None,
        },
    }
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果已写入 {OUT_PATH}")
    await dispose_engine()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="精排前后对照（真实语料 + 真实向量 + 真实重排 API）"
    )
    parser.add_argument("--gold", type=Path, default=GOLD_PATH)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--rrf-k", type=int, default=DEFAULT_RRF_K)
    parser.add_argument("--candidates", type=int, default=DEFAULT_CANDIDATES)
    parser.add_argument("--skip-rerank", action="store_true", help="只跑粗排（不出重排列）")
    args = parser.parse_args()
    return asyncio.run(_run(args.gold, args.top_k, args.rrf_k, args.candidates, args.skip_rerank))


if __name__ == "__main__":
    raise SystemExit(main())

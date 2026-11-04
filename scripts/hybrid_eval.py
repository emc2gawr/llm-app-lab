"""W5-M2 对照实验：纯向量 vs 纯 BM25 vs 混合（RRF），真实语料 + 真实向量。

gold 取自 W4 的 `eval_api.json`（每条 query 在纯向量下的 top-1，我人工确认过是
"该答的那一页"）。这不是标注集 —— W6 会做 120 条带标注的评测集；现在这 6 条
只够回答一个粗问题：**混合是不是把 BM25 的强项捞回来了、有没有把向量的强项弄丢**。

指标口径（都按 (文件, 页码) 这粒度，不按切片）：

- `page@1`：top-1 命中 gold 页的比例；
- `MRR`：gold 页在 top-5 里的名次倒数（没进 top-5 记 0）；
- `重叠`：与纯向量 top-5 的重合条数 / 5，衡量"融合改了多少"；
- 延迟：不含 embedding 的检索耗时（bm25 模式在 API 里还会省掉一次 embedding）。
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
from lab.rag.hybrid import DEFAULT_RRF_K, RETRIEVAL_MODES, hybrid_search

QUERIES = [
    "央行怎么看待流动性投放",
    "注意力机制解决了什么问题",
    "怎么做稠密段落检索",
    "住房公积金的缴存比例怎么定",
    "how to improve retrieval recall",
    "为什么要做数据要素市场化配置",
]

MODES = ("vector", "bm25", "hybrid")

# 语料与评测数据都在仓库外（同样遵守 D6 的"数据不进 git"）
GOLD_PATH = Path("/mnt/e/learn/_w4_stage/M09/data/eval_api.json")
OUT_PATH = Path("/mnt/e/learn/_w5_stage/data/eval_hybrid.json")


def _gold_from(path: Path) -> dict[str, tuple[str, int]]:
    """从 W4 的评测结果里取每条 query 的 gold（文件名, 页码）。"""
    if not path.is_file():
        return {}
    payload: Any = json.loads(path.read_text(encoding="utf-8"))
    # W4 的结果文件是 list[{query, hits}]；兼容老格式 dict{"results": [...]}
    items = payload if isinstance(payload, list) else payload.get("results", [])
    gold: dict[str, tuple[str, int]] = {}
    for item in items:
        hits = item.get("hits") or []
        if not hits:
            continue
        gold[item["query"]] = (hits[0]["filename"], int(hits[0]["page"]))
    return gold


def _key(hit: Any) -> tuple[str, int]:
    return (hit.filename, hit.page)


async def _run(gold_path: Path, top_k: int, rrf_k: int) -> int:
    settings = get_settings()
    embedder = make_embedder(settings)
    gold = _gold_from(gold_path)
    print(f"gold：{len(gold)} 条（来自 {gold_path}）")

    results: dict[str, list[dict[str, Any]]] = {mode: [] for mode in MODES}
    embed_ms: list[float] = []

    sessionmaker = get_sessionmaker()
    async with sessionmaker() as session:
        for query in QUERIES:
            started = time.perf_counter()
            vectors = await embedder.embed([query])
            embed_ms.append((time.perf_counter() - started) * 1000)
            vector = vectors[0]

            per_mode: dict[str, list[Any]] = {}
            for mode in MODES:
                t0 = time.perf_counter()
                hits = await hybrid_search(
                    session,
                    vector if mode != "bm25" else [],
                    query,
                    top_k=top_k,
                    mode=mode,
                    rrf_k=rrf_k,
                )
                elapsed = (time.perf_counter() - t0) * 1000
                per_mode[mode] = hits
                results[mode].append(
                    {
                        "query": query,
                        "elapsed_ms": round(elapsed, 2),
                        "hits": [
                            {
                                "rank": rank,
                                "filename": hit.filename,
                                "page": hit.page,
                                "score": round(hit.score, 6),
                                "distance": None
                                if hit.distance is None
                                else round(hit.distance, 4),
                                "matched_by": hit.matched_by,
                                "vector_rank": hit.vector_rank,
                                "lexical_rank": hit.lexical_rank,
                            }
                            for rank, hit in enumerate(hits, start=1)
                        ],
                    }
                )

            vector_pages = {_key(hit) for hit in per_mode["vector"]}
            print(f"\n■ {query}")
            for mode in MODES:
                hits = per_mode[mode]
                if not hits:
                    print(f"  {mode:<7} （无命中）")
                    continue
                top = hits[0]
                distance = "—" if top.distance is None else f"d={top.distance:.3f}"
                overlap = len({_key(hit) for hit in hits} & vector_pages)
                print(
                    f"  {mode:<7} {top.filename[:38]:<38} p{top.page:<3} {distance:<9}"
                    f" score={top.score:>7.4f} 与向量重叠={overlap}/{len(hits)}"
                )

    print("\n| 模式 | page@1 | MRR | 平均检索 ms | p50 ms |")
    print("| --- | --- | --- | --- | --- |")
    summary: dict[str, Any] = {}
    for mode in MODES:
        rows = results[mode]
        hits = 0
        rr = 0.0
        latencies: list[float] = []
        for row in rows:
            latencies.append(row["elapsed_ms"])
            target = gold.get(row["query"])
            if target is None:
                continue
            pages = [(hit["filename"], hit["page"]) for hit in row["hits"]]
            if pages and pages[0] == target:
                hits += 1
            for rank, page in enumerate(pages, start=1):
                if page == target:
                    rr += 1.0 / rank
                    break
        n = len(rows) or 1
        summary[mode] = {
            "page_at_1": hits / n,
            "mrr": rr / n,
            "avg_ms": statistics.fmean(latencies) if latencies else 0.0,
            "p50_ms": statistics.median(latencies) if latencies else 0.0,
            "runs": rows,
        }
        print(
            f"| {mode} | {hits}/{len(rows)} | {rr / n:.3f} | "
            f"{summary[mode]['avg_ms']:.1f} | {summary[mode]['p50_ms']:.1f} |"
        )

    print(
        f"\nembedding：平均 {statistics.fmean(embed_ms):.1f} ms（{len(embed_ms)} 次，"
        f"模型 {settings.embedding_model}）"
    )
    out = OUT_PATH
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "corpus": "21 份 / 1587 切片（真实向量 text-embedding-v3）",
        "top_k": top_k,
        "rrf_k": rrf_k,
        "modes": list(RETRIEVAL_MODES),
        "embedding_avg_ms": round(statistics.fmean(embed_ms), 2),
        "summary": summary,
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果已写入 {out}")
    await dispose_engine()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="三模式检索对照（真实语料）")
    parser.add_argument(
        "--gold",
        type=Path,
        default=GOLD_PATH,
        help="W4 的纯向量评测结果，用来取 gold 页",
    )
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--rrf-k", type=int, default=DEFAULT_RRF_K, help="RRF 的平滑常数")
    args = parser.parse_args()
    return asyncio.run(_run(args.gold, args.top_k, args.rrf_k))


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python
"""在真实语料上跑「解析 → 清洗 → 切片」，看切片的真实分布。

为什么要这个脚本：`chunk_size=400` 是个**预算**，不是保证。真实文档里会有
长表格（不切）、超长句（硬切）、整段只有一个标题（几 token 的碎片）。
不把分布打出来，就不知道预算是被遵守了、还是被"某一种文档形态"打破了。

打印：每份的 页数 / 切片数 / 平均 token / p50 / p90 / 最大 / 表格切片数 /
超预算切片数 / 硬切次数 / 耗时；末尾是全局分布和按 bucket 的直方图。
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

from lab.core.config import get_settings
from lab.rag.chunking import chunk_document
from lab.rag.cleaning import clean_document
from lab.rag.parsing import parse_document

#: 直方图分桶。400 是默认 chunk_size，所以 300-400 / 400-500 两桶最值得看。
BUCKETS: tuple[tuple[int, int, str], ...] = (
    (0, 100, "<100"),
    (100, 200, "100-200"),
    (200, 300, "200-300"),
    (300, 400, "300-400"),
    (400, 500, "400-500"),
    (500, 10**9, ">500"),
)


def _iter_files(root: Path, *, recursive: bool, limit: int | None) -> list[Path]:
    patterns = ("**/*" if recursive else "*",)
    seen: list[Path] = []
    for pattern in patterns:
        for path in sorted(root.glob(pattern)):
            if path.is_file() and not path.name.startswith("."):
                seen.append(path)
    if limit is not None:
        return seen[:limit]
    return seen


def _percentile(values: list[int], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = min(len(ordered) - 1, max(0, round(ratio * (len(ordered) - 1))))
    return float(ordered[position])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="语料切片分布报告")
    parser.add_argument("--dir", type=Path, default=Path("/mnt/e/learn/_corpus"))
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--recursive", action="store_true", help="递归扫子目录（默认）")
    scope.add_argument("--no-recursive", action="store_true", help="只扫当前层")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--strict", action="store_true", help="有文件失败时退出码 1")
    args = parser.parse_args(argv)

    settings = get_settings()
    files = _iter_files(args.dir, recursive=not args.no_recursive, limit=args.limit)
    if not files:
        print(f"!! 目录里没有文件：{args.dir}")
        return 1

    print(
        f"chunk_size={settings.chunk_size} token / overlap={settings.chunk_overlap} token"
        f"（估算器：启发式，CJK 1 字 1 token）"
    )
    header = (
        f"{'文件':<58}{'页':>4}{'切片':>6}{'平均':>6}{'p50':>6}"
        f"{'p90':>6}{'最大':>6}{'表格':>5}{'超预算':>7}{'硬切':>5}{'ms':>6}"
    )
    print(header)
    print("-" * len(header))

    failures: list[tuple[str, str]] = []
    all_tokens: list[int] = []
    kind_counter: Counter[str] = Counter()
    reason_counter: Counter[str] = Counter()
    total_chunks = 0
    total_pages = 0
    table_chunks = 0
    oversized_chunks = 0
    hard_splits = 0
    started = time.perf_counter()

    for path in files:
        began = time.perf_counter()
        try:
            parsed = parse_document(path)
            cleaned = clean_document(parsed)
            drafts = chunk_document(cleaned.document)
        except Exception as exc:  # noqa: BLE001 - 报告脚本要吞掉单份失败继续跑
            failures.append((path.name, f"[{getattr(exc, 'code', 'error')}] {exc}"))
            continue

        tokens = [draft.token_count for draft in drafts]
        all_tokens.extend(tokens)
        total_chunks += len(drafts)
        total_pages += cleaned.document.page_count
        doc_tables = sum(1 for draft in drafts if draft.kind == "table")
        doc_oversized = sum(1 for draft in drafts if draft.oversized)
        doc_hard = sum(1 for draft in drafts for reason in draft.reasons if reason == "hard_split")
        table_chunks += doc_tables
        oversized_chunks += doc_oversized
        hard_splits += doc_hard
        for draft in drafts:
            kind_counter[draft.kind] += 1
            for reason in draft.reasons:
                reason_counter[reason] += 1

        elapsed_ms = (time.perf_counter() - began) * 1000
        name = path.name if len(path.name) <= 56 else path.name[:53] + "..."
        print(
            f"{name:<58}{cleaned.document.page_count:>4}{len(drafts):>6}"
            f"{statistics.mean(tokens) if tokens else 0:>6.0f}"
            f"{_percentile(tokens, 0.5):>6.0f}{_percentile(tokens, 0.9):>6.0f}"
            f"{max(tokens) if tokens else 0:>6}{doc_tables:>5}{doc_oversized:>7}"
            f"{doc_hard:>5}{elapsed_ms:>6.0f}"
        )

    elapsed = (time.perf_counter() - started) * 1000
    print("-" * len(header))
    if failures:
        print(f"\n解析失败 {len(failures)} 份：")
        for name, reason in failures:
            print(f"  !! {name}: {reason}")

    print(f"\n合计 {len(files) - len(failures)} 份成功：{total_pages} 页 / {total_chunks} 个切片")
    if all_tokens:
        print(
            f"token 分布：平均 {statistics.mean(all_tokens):.0f} / "
            f"p50 {_percentile(all_tokens, 0.5):.0f} / "
            f"p90 {_percentile(all_tokens, 0.9):.0f} / "
            f"最大 {max(all_tokens)} / 最小 {min(all_tokens)}"
        )
        print("直方图（每行一个桶）：")
        for low, high, label in BUCKETS:
            count = sum(1 for value in all_tokens if low <= value < high)
            share = count / len(all_tokens) if all_tokens else 0
            bar = "#" * round(share * 40)
            print(f"  {label:>9} {count:>5} ({share:>5.1%}) {bar}")
    print(f"kind 分布：{dict(kind_counter)}")
    print(f"切分原因：{dict(reason_counter)}")
    print(f"表格切片 {table_chunks} / 超预算切片 {oversized_chunks} / 硬切片段 {hard_splits}")
    print(f"总耗时 {elapsed:.0f}ms（含解析与清洗，平均 {elapsed / max(1, len(files)):.0f}ms/份）")

    return 1 if failures and args.strict else 0


if __name__ == "__main__":
    sys.exit(main())

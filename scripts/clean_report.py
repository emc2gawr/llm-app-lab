"""D3：在真实语料上量"清洗前 → 清洗后"的变化（不连数据库、不调模型、不花钱）。

为什么要有这个脚本：

    清洗规则全是启发式（去页眉靠 bbox + 重复、标题靠正则），单测只能证明"规则按预期跑"，
    证明不了"在真实中文公文上删对了"。这个脚本把每份文件的四个数字摊开：

        字符降幅 —— 降太多往往是误删正文，降太少往往是没有页眉可删（或者规则没命中）
        删块     —— 页眉页脚页码 + 清洗后为空的块
        合并     —— 硬换行合并次数（PDF 一份 40 页公文通常几百次）
        表格/标题 —— 转成 Markdown 的表格数、推断出层级的标题数

    第四列以后全部来自 `CleanStats`，和单测断言的是同一份数据 —— 报告里的数字不是手数的。

用法：
    uv run python scripts/clean_report.py --dir /mnt/e/learn/_corpus --recursive
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from lab.rag.cleaning import clean_document
from lab.rag.errors import ParseError
from lab.rag.parsing import SUPPORTED_SUFFIXES, parse_document

DEFAULT_DIR = Path("/mnt/e/learn/_corpus")

_HEADER = (
    f"{'文件':<44}{'页':>4}{'字符前':>9}{'字符后':>9}{'降幅':>8}"
    f"{'删块':>6}{'合并':>6}{'表格':>6}{'标题':>6}{'ms':>7}"
)


def _iter_files(root: Path, *, recursive: bool, limit: int | None) -> list[Path]:
    if not root.is_dir():
        raise SystemExit(f"目录不存在：{root}")
    pattern = "**/*" if recursive else "*"
    files = [
        path
        for path in sorted(root.glob(pattern))
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
    ]
    return files[:limit] if limit else files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清洗前后对比报告（不写库）")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="语料目录")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--recursive", action="store_true", help="递归扫子目录（默认）")
    scope.add_argument("--no-recursive", action="store_true", help="只扫当前层")
    parser.add_argument("--limit", type=int, default=None, help="最多看几份（调试用）")
    parser.add_argument("--strict", action="store_true", help="有解析失败时退出码 1")
    args = parser.parse_args(argv)

    files = _iter_files(args.dir, recursive=not args.no_recursive, limit=args.limit)
    if not files:
        print(f"没有可解析的文件：{args.dir}")
        return 1

    print(_HEADER)
    pages_total = 0
    chars_before_total = 0
    chars_after_total = 0
    dropped_total = 0
    merged_total = 0
    tables_total = 0
    headings_total = 0
    elapsed_total = 0.0
    failures: list[tuple[str, str]] = []
    succeeded = 0

    for path in files:
        started = time.perf_counter()
        try:
            parsed = parse_document(path)
            result = clean_document(parsed)
        except ParseError as exc:
            failures.append((path.name, f"[{exc.code}] {exc.message}"))
            print(f"{path.name:<44} 失败 [{exc.code}] {exc.message}")
            continue
        elapsed_ms = (time.perf_counter() - started) * 1000
        stats = result.stats
        succeeded += 1
        pages_total += parsed.page_count
        chars_before_total += stats.chars_before
        chars_after_total += stats.chars_after
        dropped_total += stats.dropped_blocks
        merged_total += stats.merged_lines
        tables_total += stats.tables_converted
        headings_total += stats.headings_inferred
        elapsed_total += elapsed_ms
        print(
            f"{path.name:<44}{parsed.page_count:>4}{stats.chars_before:>9}"
            f"{stats.chars_after:>9}{stats.removed_ratio:>7.1%}"
            f"{stats.dropped_blocks:>6}{stats.merged_lines:>6}"
            f"{stats.tables_converted:>6}{stats.headings_inferred:>6}{elapsed_ms:>7.0f}"
        )

    removed = chars_before_total - chars_after_total
    ratio = removed / chars_before_total if chars_before_total else 0.0
    print("")
    print(
        f"合计 {succeeded} 份成功"
        + (f" / {len(failures)} 份失败" if failures else "")
        + f"：{pages_total} 页"
    )
    print(f"字符：{chars_before_total} → {chars_after_total}（-{removed}，-{ratio:.1%}）")
    print(
        f"删块 {dropped_total} / 合并硬换行 {merged_total} / "
        f"表格转 Markdown {tables_total} / 推断标题 {headings_total}"
    )
    if elapsed_total:
        print(f"总耗时 {elapsed_total:.0f}ms（含解析，平均 {elapsed_total / succeeded:.0f}ms/份）")
    for name, message in failures:
        print(f"  失败：{name} {message}")
    return 1 if (failures and args.strict) else 0


if __name__ == "__main__":
    sys.exit(main())

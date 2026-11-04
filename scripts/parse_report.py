"""解析报告：对一批真实文档跑 `parse_document()`，打一张表。

用途有三个：
1. D2/D3 的验收 —— 真实语料（`E:/learn/_corpus/`）跑一遍，看每份文档的页数/字符数/空页；
2. 回归 —— 换了解析器版本或清洗规则，跑同一批文件看数字有没有异常跳变；
3. 定位脏数据 —— 空页多的多半是扫描件，字符数骤降的多半是编码或版面问题。

它不是单测：真实语料不进 git，CI 上跑不了。单测负责"契约对不对"，它负责"脏文件扛不扛得住"。

用法：
    uv run python scripts/parse_report.py /path/to/a.pdf /path/to/b.pdf
    uv run python scripts/parse_report.py --dir /path/to/corpus --recursive
    uv run python scripts/parse_report.py --dir /path/to/corpus --strict   # 有失败就退出码 1
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from lab.rag.errors import ParseError
from lab.rag.parsing import parse_document
from lab.rag.types import ParsedDocument

COLUMNS = (
    ("文件", 46),
    ("类型", 5),
    ("页", 4),
    ("字符", 8),
    ("块", 6),
    ("空页", 5),
    ("图", 4),
    ("书签", 5),
    ("耗时ms", 7),
)


def collect(paths: list[str], directory: str | None, recursive: bool) -> list[Path]:
    """把命令行给的文件/目录展开成排序后的文件列表（排序是为了输出稳定、可 diff）。"""
    found = [Path(p) for p in paths]
    if directory:
        root = Path(directory)
        pattern = "**/*" if recursive else "*"
        found.extend(sorted(p for p in root.glob(pattern) if p.is_file()))
    return sorted(found)


def _row(name: str, doc: ParsedDocument | None, elapsed_ms: float) -> str:
    if doc is None:
        return f"{name[:46]:<46}  {'解析失败':>38}"
    empty_pages = sum(1 for page in doc.pages if page.is_empty)
    cells = (
        f"{name[:46]:<46}",
        f"{doc.doc_type:>5}",
        f"{doc.page_count:>4}",
        f"{doc.text_length:>8}",
        f"{doc.block_count:>6}",
        f"{empty_pages:>5}",
        f"{sum(page.image_count for page in doc.pages):>4}",
        f"{len(doc.toc):>5}",
        f"{elapsed_ms:>7.1f}",
    )
    return "  ".join(cells)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="对一批文档跑解析并打表")
    parser.add_argument("paths", nargs="*", help="一个或多个文件")
    parser.add_argument("--dir", help="目录（配合 --recursive 可递归）")
    parser.add_argument("--recursive", action="store_true", help="递归子目录")
    parser.add_argument("--strict", action="store_true", help="有解析失败的文档时退出码 1")
    args = parser.parse_args(argv)

    files = collect(args.paths, args.dir, args.recursive)
    if not files:
        print("没有找到要解析的文件", file=sys.stderr)
        return 2

    header = "  ".join(f"{title:>{width}}" for title, width in COLUMNS)
    print(header)
    print("-" * len(header))

    ok = 0
    failures: list[tuple[str, ParseError]] = []
    total_pages = 0
    total_chars = 0
    total_ms = 0.0
    slowest = ("", 0.0)

    for path in files:
        started = time.perf_counter()
        try:
            doc = parse_document(path)
        except ParseError as exc:
            elapsed = (time.perf_counter() - started) * 1000
            total_ms += elapsed
            failures.append((str(path), exc))
            print(_row(path.name, None, elapsed))
            print(f"      ↳ [{exc.code}] {exc.message}")
            continue
        elapsed = (time.perf_counter() - started) * 1000
        total_ms += elapsed
        ok += 1
        total_pages += doc.page_count
        total_chars += doc.text_length
        if elapsed > slowest[1]:
            slowest = (path.name, elapsed)
        print(_row(path.name, doc, elapsed))

    print("-" * len(header))
    print(
        f"共 {len(files)} 份：成功 {ok} / 失败 {len(failures)}；"
        f"合计 {total_pages} 页、{total_chars} 字符；总耗时 {total_ms:.0f}ms"
    )
    if ok:
        print(
            f"平均 {total_ms / len(files):.1f}ms/份，"
            f"{total_pages / ok:.1f} 页/份，"
            f"最慢 {slowest[0]}（{slowest[1]:.0f}ms）"
        )
    if failures:
        print("失败清单：")
        for name, exc in failures:
            print(f"  - {name}  [{exc.code}] {exc.message}")
        return 1 if args.strict else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

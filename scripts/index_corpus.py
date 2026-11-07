"""D5 入口：把语料目录里的文件批量索引进 pgvector。

用法：

    uv run python scripts/index_corpus.py --dry-run            # 只跑 解析→清洗→切片，不碰数据库
    uv run python scripts/index_corpus.py --embedder hash      # 离线确定性向量，验证入库+检索链路
    uv run python scripts/index_corpus.py                      # 真实通义 text-embedding-v3（要 key）

`--dry-run` 和 `--embedder hash` 是两个不同的兜底层次：
前者连数据库都不连（只验证切分得出什么），后者真的写库（验证批次/去重/写库/索引）。
这也是为什么"没有 key 也能演示 D5"——但必须说清楚：hash 向量没有语义，
检索质量只能用真实 embedding 评估。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import delete, func, select

from lab.core.config import get_settings
from lab.db.models import Document
from lab.db.session import dispose_engine, get_sessionmaker
from lab.rag.chunking import chunk_document
from lab.rag.cleaning import clean_document
from lab.rag.embedding.base import Embedder
from lab.rag.embedding.cache import MemoryEmbeddingCache
from lab.rag.embedding.dashscope import make_embedder
from lab.rag.errors import AppError
from lab.rag.indexing import index_document
from lab.rag.parsing import SUPPORTED_SUFFIXES, parse_document

_CORPUS = Path("/mnt/e/learn/_corpus")


def _collect(directory: Path, *, recursive: bool, limit: int | None) -> list[Path]:
    pattern = "**/*" if recursive else "*"
    files = sorted(
        path
        for path in directory.glob(pattern)
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
    )
    if limit is not None:
        files = files[:limit]
    return files


def _dry_run_one(path: Path, *, chunk_size: int, chunk_overlap: int) -> tuple[int, int]:
    """不碰数据库：解析 → 清洗 → 切片，返回 (页数, 切片数)。"""
    parsed = parse_document(path)
    cleaned = clean_document(parsed)
    drafts = chunk_document(cleaned.document, chunk_size=chunk_size, overlap=chunk_overlap)
    return parsed.page_count, len(drafts)


async def _index_all(
    files: list[Path],
    *,
    embedder: Embedder,
    strict: bool,
    chunk_size: int,
    chunk_overlap: int,
    reset: bool,
) -> int:
    total_pages = 0
    total_chunks = 0
    total_embedded = 0
    total_reused = 0
    total_calls = 0
    skipped = 0
    failures: list[tuple[Path, str]] = []
    cache = MemoryEmbeddingCache()

    print(
        f"{'文件':60s} {'页':>4s} {'切片':>5s} {'新算':>5s} {'复用':>5s} "
        f"{'API':>4s} {'跳过':>4s} {'ms':>7s}"
    )
    print("-" * 100)

    async with get_sessionmaker()() as session:
        if reset:
            # 清库是显式动作：换 chunk_size 重灌时幂等键（文件哈希）不会变，
            # 不清掉旧记录就会全部 skipped，实验数据其实一条都没更新。
            async with session.begin():
                before = await session.scalar(select(func.count()).select_from(Document))
                await session.execute(delete(Document))
            print(f"已清空 documents：{before or 0} 份（切片与词频级联删除）")
        for path in files:
            before_calls = embedder.api_calls
            try:
                async with session.begin():
                    stats = await index_document(
                        session,
                        path,
                        embedder=embedder,
                        cache=cache,
                        chunk_size=chunk_size,
                        chunk_overlap=chunk_overlap,
                    )
            except AppError as exc:
                failures.append((path, f"[{exc.code}] {exc.message}"))
                print(f"{path.name[:58]:60s} !! {exc.code}: {exc.message[:40]}")
                continue
            except OSError as exc:
                failures.append((path, f"[io_error] {exc}"))
                print(f"{path.name[:58]:60s} !! io_error: {exc}")
                continue

            calls = embedder.api_calls - before_calls
            if stats.skipped:
                skipped += 1
                print(
                    f"{path.name[:58]:60s} {'-':>4s} {'-':>5s} {'-':>5s} {'-':>5s} {'-':>4s} {'是':>4s} {stats.elapsed_ms:7.0f}"
                )
                continue
            total_pages += stats.page_count
            total_chunks += stats.chunk_count
            total_embedded += stats.embedded_count
            total_reused += stats.reused_count
            total_calls += calls
            print(
                f"{path.name[:58]:60s} {stats.page_count:4d} {stats.chunk_count:5d} "
                f"{stats.embedded_count:5d} {stats.reused_count:5d} {calls:4d} {'-':>4s} "
                f"{stats.elapsed_ms:7.0f}"
            )

    print("-" * 100)
    print(
        f"合计 {len(files) - len(failures) - skipped} 份新索引 / 跳过 {skipped} 份 / 失败 {len(failures)} 份："
        f"{total_pages} 页 / {total_chunks} 切片"
    )
    print(
        f"向量：新算 {total_embedded} 条（{total_calls} 次 API 调用）/ 复用 {total_reused} 条"
        f"（缓存命中率 {_ratio(total_reused, total_embedded + total_reused):.1%}）"
    )
    if failures:
        print("失败清单：")
        for path, reason in failures:
            print(f"  !! {path.name}: {reason}")
        if strict:
            return 1
    return 0


def _ratio(part: int, whole: int) -> float:
    return part / whole if whole else 0.0


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    directory = Path(args.dir)
    if not directory.is_dir():
        print(f"!! 目录不存在：{directory}", file=sys.stderr)
        return 2

    files = _collect(directory, recursive=args.recursive, limit=args.limit)
    if not files:
        print(f"!! {directory} 下没有可解析的文件", file=sys.stderr)
        return 2

    chunk_size = settings.chunk_size if args.chunk_size is None else args.chunk_size
    chunk_overlap = settings.chunk_overlap if args.chunk_overlap is None else args.chunk_overlap
    if chunk_overlap >= chunk_size:
        print(
            f"!! chunk_overlap({chunk_overlap}) 必须小于 chunk_size({chunk_size})",
            file=sys.stderr,
        )
        return 2

    if args.dry_run:
        print(f"dry-run：{len(files)} 份文件（不连数据库、不算向量）")
        print(f"切片参数：chunk_size={chunk_size} / chunk_overlap={chunk_overlap}")
        print(f"{'文件':60s} {'页':>4s} {'切片':>5s} {'ms':>7s}")
        print("-" * 84)
        failures = 0
        for path in files:
            try:
                pages, chunks = _dry_run_one(
                    path,
                    chunk_size=chunk_size,
                    chunk_overlap=chunk_overlap,
                )
            except AppError as exc:
                failures += 1
                print(f"{path.name[:58]:60s} !! {exc.code}")
                continue
            print(f"{path.name[:58]:60s} {pages:4d} {chunks:5d} {'-':>7s}")
        print("-" * 84)
        return 1 if (failures and args.strict) else 0

    embedder = make_embedder(settings, kind=args.embedder)
    try:
        return await _index_all(
            files,
            embedder=embedder,
            strict=args.strict,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            reset=args.reset_index,
        )
    finally:
        await dispose_engine()


def main() -> int:
    parser = argparse.ArgumentParser(description="把语料索引进 pgvector（W4-D5）")
    parser.add_argument("--dir", default=str(_CORPUS), help="语料目录")
    parser.add_argument(
        "--recursive",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="是否递归子目录（默认递归）",
    )
    parser.add_argument("--limit", type=int, default=None, help="只处理前 N 份")
    parser.add_argument(
        "--embedder",
        choices=("api", "local", "hash"),
        default=None,
        help=(
            "api=通义 text-embedding-v3（要 key）；local=LM Studio 本地服务；"
            "hash=离线确定性向量（验证链路用）。不传则跟随 .env 的 EMBEDDING_PROVIDER"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只跑解析→清洗→切片，不连数据库",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="有失败时退出码 1（批处理默认容忍个别坏文件）",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=None,
        help="切片目标 token 数（默认取 CHUNK_SIZE，400）；换它必须配 --reset-index",
    )
    parser.add_argument(
        "--chunk-overlap",
        type=int,
        default=None,
        help="切片重叠 token 数（默认取 CHUNK_OVERLAP，60）；必须小于 --chunk-size",
    )
    parser.add_argument(
        "--reset-index",
        action="store_true",
        help="先清空 documents（级联删切片与词频）再灌库；换 chunk_size 时必填",
    )
    args = parser.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""校验发布 zip 的「可安装契约」：唯一顶层目录 / 恰好一个 wheel / 三件套齐 / start.sh 可执行 / 无 zip slip。

构建脚本会随代码漂移，验证必须独立于构建；用法: python scripts/verify_release_zip.py [--expect-version 0.4.0] [dist/*.zip]"""

from __future__ import annotations

import argparse
import sys
import tomllib
import zipfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]

#: zip 里必须有的三件套。wheel 单独验（数量与命名都要对）。
_REQUIRED = ("start.sh", "start.ps1", "README.md")


def _project_version() -> str:
    """从 pyproject.toml 读版本号。读不到就抛，不猜。"""
    with (_REPO_ROOT / "pyproject.toml").open("rb") as f:
        return str(tomllib.load(f)["project"]["version"])


def _pick_zip(explicit: Path | None) -> Path:
    """没给路径时在 dist/ 里找唯一的 zip（唯一性是故意的：有旧版 zip 时「找到一个就验」可能验的是上一版）。"""
    if explicit is not None:
        return explicit

    candidates = sorted((_REPO_ROOT / "dist").glob("*.zip"))
    if len(candidates) != 1:
        message = (
            f"dist/ 里应当恰好有 1 个 zip，实际 {len(candidates)} 个："
            f"{[p.name for p in candidates]}"
        )
        raise SystemExit(f"ERROR: {message}（用参数指定要验的那个）")
    return candidates[0]


def verify(zip_path: Path, expected_version: str | None) -> bool:
    """跑完四类校验，返回是否全过。失败原因逐条打印，不在第一个错就退出。"""
    ok = True

    def fail(message: str) -> None:
        nonlocal ok
        ok = False
        print(f"  ERROR {message}")

    with zipfile.ZipFile(zip_path) as zf:
        infos = {i.filename: i for i in zf.infolist()}
        names = [n for n in infos if not n.endswith("/")]

    print(f"zip：{zip_path.name}（{zip_path.stat().st_size:,} B，{len(names)} 个条目）")

    if not names:
        fail("zip 是空的")
        return ok

    top_level = {n.split("/", 1)[0] for n in names}
    if len(top_level) != 1:
        fail(f"顶层目录不唯一：{sorted(top_level)}（解压后会是散文件）")
        return ok  # 后面的路径拼不出来，继续没有意义

    root = top_level.pop()
    if not root.startswith("llm-app-lab-"):
        fail(f"顶层目录名不是 llm-app-lab-<version>：{root}")

    # 目录名里的版本必须和 wheel 名里的一致：两个都错但错得一样也算一致，
    # 所以要再和 expected_version 比一次。
    zip_version = root.removeprefix("llm-app-lab-")
    print(f"  顶层目录：{root}/")

    if expected_version is not None and zip_version != expected_version:
        fail(f"目录名里的版本 {zip_version} != 期望 {expected_version}（改完版本号忘了重建包？）")

    wheels = [n for n in names if n.endswith(".whl")]
    if len(wheels) != 1:
        fail(f"wheel 数量应为 1，实际 {len(wheels)}：{[Path(w).name for w in wheels]}")
    else:
        wheel_name = Path(wheels[0]).name
        print(f"  wheel：{wheel_name}")
        if not wheel_name.startswith(f"lab-{zip_version}-"):
            fail(f"wheel 名里的版本与目录名不一致：{wheel_name} vs {zip_version}")

    for required in _REQUIRED:
        if f"{root}/{required}" in infos:
            print(f"  {required}")
        else:
            fail(f"缺少 {required}")

    sh_name = f"{root}/start.sh"
    if sh_name in infos:
        # external_attr 的高 16 位是 st_mode；zip 格式能存 Unix 权限位，
        # 但 `zipfile.ZipFile.writestr` 默认不写，必须显式设 external_attr。
        mode = infos[sh_name].external_attr >> 16
        if mode & 0o111:
            print(f"  start.sh 有可执行位（{mode:o}）")
        else:
            fail(
                f"start.sh 没有可执行位（{mode:o}）—— 解压后 ./start.sh 会 Permission denied"
                "（bash start.sh 又能跑，所以只有一半用户会撞上）"
            )

    # zip slip：所有条目都必须在顶层目录下。
    for bad in names:
        if not bad.startswith(f"{root}/"):
            fail(f"条目不在 {root}/ 下：{bad}")
        if ".." in Path(bad).parts:
            fail(f"条目里有 ..：{bad}")

    return ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="verify_release_zip.py",
        description="校验发布 zip 的可安装契约（顶层目录 / wheel / 启动脚本权限位 / zip slip）。",
    )
    parser.add_argument(
        "zip", nargs="?", type=Path, help="要验的 zip；省略则在 dist/ 里找唯一的那个"
    )
    parser.add_argument(
        "--expect-version",
        default=None,
        help="期望的版本号；省略时从 pyproject.toml 读",
    )
    args = parser.parse_args(argv)

    zip_path = _pick_zip(args.zip)
    if not zip_path.is_file():
        print(f"ERROR: 找不到 {zip_path}", file=sys.stderr)
        return 1

    expected = args.expect_version if args.expect_version is not None else _project_version()
    print(f"期望版本：{expected}")

    ok = verify(zip_path, expected)
    if not ok:
        print("\n校验失败。", file=sys.stderr)
        return 1

    print("\n校验通过：顶层目录唯一、wheel 与版本对得上、三件套齐全、start.sh 可执行。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

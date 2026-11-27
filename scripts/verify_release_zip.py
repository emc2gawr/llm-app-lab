#!/usr/bin/env python3
"""校验发布 zip 的「可安装契约」—— 打出来了不等于装得上。

为什么要有这个脚本：`scripts/build_release.sh` 的第 4 步已经把同样的四件事
（唯一顶层目录 / wheel 一个 / 三件套齐全 / start.sh 可执行位）验了一遍，
但那是**构建时**验的，而 W9 出的事故是另一个形状 —— 构建脚本当天是对的，
CI 里却没人**再验一次**，于是「修 `--tmpfs` 之前」的旧 zip 挂在了 release 上
整整三天，下载下来 `run_code` 一律 `execvp ... No such file or directory`。
构建脚本会随代码漂移，验证必须能独立跑在**任何**已有的 zip 上。

它验的不是「内容对不对」（那是测试的事），而是「这个 zip 交给用户之后，
解压 + `./start.sh` 这条路径上会不会因为打包失误而断掉」。四类失误都不会
让打包过程报错，所以只能事后验：

  1. **顶层目录不止一层或名字不对** → 解压到下载文件夹里是一堆散文件，
     或者 `cd llm-app-lab-<version>` 这个所有人都照抄的路径不存在。
  2. **wheel 不在或不止一个** → 前者装不上；后者 `dist/*.whl` 通配到两个，
     `uv pip install dist/*.whl` 直接报错。
  3. **`start.sh` 没有可执行位** → `./start.sh` 是 Permission denied，而
     `bash start.sh` 又能跑，于是只有一半用户会撞上（W8 踩过）。
  4. **zip slip / 条目跑出顶层目录** → 解压会往上层写文件。

用法：

    python scripts/verify_release_zip.py dist/llm-app-lab-0.4.0.zip
    python scripts/verify_release_zip.py            # 自动找 dist/ 里唯一的 zip
    python scripts/verify_release_zip.py --expect-version 0.4.0 dist/*.zip

`--expect-version` 不给时从 `pyproject.toml` 读 —— CI 里 checkout 出来就是
「这个提交声称的版本」，拿它比 zip 里的目录名与 wheel 名，能当场抓住
「改了版本号忘了重建包」。
"""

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
    """没给路径时，在 dist/ 里找唯一的 zip。

    唯一性是有意的：`dist/` 里躺着两版 zip（旧版没删）时，CI 若「找到一个
    就验」，验的可能是上一版 —— 那正是这道校验要防的假绿。
    """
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

    # ---- 1) 只有一个顶层目录，且名字带版本 --------------------------------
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

    # ---- 2) wheel 恰好一个，名字对得上版本 -------------------------------
    wheels = [n for n in names if n.endswith(".whl")]
    if len(wheels) != 1:
        fail(f"wheel 数量应为 1，实际 {len(wheels)}：{[Path(w).name for w in wheels]}")
    else:
        wheel_name = Path(wheels[0]).name
        print(f"  wheel：{wheel_name}")
        if not wheel_name.startswith(f"lab-{zip_version}-"):
            fail(f"wheel 名里的版本与目录名不一致：{wheel_name} vs {zip_version}")

    # ---- 3) 三件套齐全，start.sh 有可执行位 ------------------------------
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

    # ---- 4) zip slip：所有条目都必须在顶层目录下 -------------------------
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

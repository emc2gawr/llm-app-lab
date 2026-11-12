#!/usr/bin/env python3
"""校验 wheel 里的部署资产真的能被 `lab serve` / `lab doctor` 找到。

为什么要有这个脚本：compose.yaml 和 alembic/ 缺失的表现比前端缺失隐蔽得多。
服务照常启动、页面照常打开，只是 `lab serve` 会说「跳过数据库」、
`lab doctor` 说「读不到迁移脚本」—— 用户会以为是自己配错，而不是包打漏了。

为什么是独立脚本而不是 CI 里的 heredoc：YAML 的 `run: |` 会把每一行都缩进，
而 bash heredoc 的结束标记（`PY`）必须顶格。两者叠在一起，结束标记永远匹配不上，
heredoc 会一直吃到文件结尾，脚本内容就变成了「没执行、也没报错」。

用法（在装好 wheel 的 venv 里、从任意目录跑）：

    /path/to/venv/bin/python scripts/verify_packaged_assets.py
    /path/to/venv/bin/python scripts/verify_packaged_assets.py --expect-installed

不给 --expect-installed 时，只校验资产存在（在仓库检出里跑也成立）。
给了则额外要求 `repo_root()` 为 None —— 那说明 lab 是从 wheel 装的，
而不是可编辑安装捡到了仓库里的文件。
"""

from __future__ import annotations

import argparse
import os
import sys

# 红线：compose.yaml 里的项目名一改，`docker compose` 会新建一套卷，
# 用户原来的 21 份文档看起来就「没了」。这里钉死它。
#
# 必须逐列精确比较，不能用 `"name: llm-gateway" in text`：那样
# `name: llm-gateway-broken` 也会命中 —— 正是要拦的情况被它放过去了。
COMPOSE_PROJECT_NAME = "llm-gateway"


def _report(problems: list[str]) -> None:
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    for item in problems:
        print(f"::error::{item}" if in_actions else f"错误：{item}")


def _compose_project_name(compose_text: str) -> str | None:
    """取出 compose.yaml 顶层的 `name:` 值。

    只看顶格的行（没有前导空格）—— 服务内部的缩进 key 不算。
    """
    for raw in compose_text.splitlines():
        if not raw or raw[0] in " \t#":
            continue
        key, sep, value = raw.partition(":")
        if sep and key.strip() == "name":
            return value.strip().strip("\"'")
    return None


def _check_compose(problems: list[str]) -> None:
    import lab.paths as paths

    compose = paths.compose_file()
    if not compose.is_file():
        problems.append(f"compose_file() 不存在：{compose}")
        return

    actual = _compose_project_name(compose.read_text(encoding="utf-8"))
    if actual != COMPOSE_PROJECT_NAME:
        problems.append(
            f"compose.yaml 的顶层 name 是 {actual!r}，应为 {COMPOSE_PROJECT_NAME!r}"
            f"（改了项目名会新建一套卷，用户原来的数据会看起来消失了）：{compose}"
        )


def _check_migrations(problems: list[str]) -> None:
    import lab.paths as paths

    migrations = paths.migrations_dir()
    if not migrations.is_dir():
        problems.append(f"migrations_dir() 不存在：{migrations}")
        return

    for part in ("env.py", "script.py.mako"):
        if not (migrations / part).is_file():
            problems.append(f"migrations_dir() 缺 {part}：{migrations}")

    versions_dir = migrations / "versions"
    if not versions_dir.is_dir():
        problems.append(f"migrations_dir()/versions 不存在：{migrations}")
        return

    versions = sorted(versions_dir.glob("*.py"))
    if not versions:
        problems.append(f"migrations_dir()/versions 里一个迁移脚本都没有：{migrations}")
        return
    print(f"迁移脚本 {len(versions)} 个")


def _check_web_assets(problems: list[str]) -> None:
    import lab.paths as paths

    assets = paths.web_assets_dir()
    if not (assets / "index.html").is_file():
        problems.append(f"web_assets_dir() 里没有 index.html：{assets}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验随 wheel 分发的部署资产")
    parser.add_argument(
        "--expect-installed",
        action="store_true",
        help="要求 lab 是安装的（repo_root() 为 None），而不是检出里的可编辑安装",
    )
    args = parser.parse_args(argv)

    import lab.paths as paths

    problems: list[str] = []

    root = paths.repo_root()
    if args.expect_installed and root is not None:
        problems.append(f"repo_root() 应为 None（说明跑的是仓库代码），实际 {root}")

    _check_compose(problems)
    _check_migrations(problems)
    _check_web_assets(problems)

    print("compose_file()   =", paths.compose_file())
    print("migrations_dir() =", paths.migrations_dir())
    print("web_assets_dir() =", paths.web_assets_dir())

    if problems:
        _report(problems)
        return 1

    print("部署资产齐全")
    return 0


if __name__ == "__main__":
    sys.exit(main())

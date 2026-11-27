"""W8-A3/A4：`lab` 命令行 —— `serve` / `init` / `doctor`。

和 `llm-cli`（`lab/cli.py`）的关系：那个是 W1 的单命令工具（发一次 chat），
保持原样不动；这个是**应用入口**，管的是「把服务跑起来」这件事。拆成两个
入口而不是合并，是因为它们的失败模式完全不同 —— `llm-cli` 失败于上游
（超时、401），`lab` 失败于本机环境（没装 Docker、没初始化、前端产物缺失）。
混在一起，`--help` 会长到没人看完。

模块布局：

    lab/__init__.py      -> main()，只做 argparse 分发
    lab/app/docker.py    -> docker CLI 封装（A4）
    lab/app/init.py      -> lab init
    lab/app/doctor.py    -> lab doctor
    lab/app/serve.py     -> lab serve

**为什么 `main()` 在 `__init__.py` 里**：`[project.scripts] lab = "lab:main"`
已经这么写了，改入口名会让所有文档和已装环境的脚本失效。

**子命令的 import 全部延后到分发时刻**（`_dispatch` 里）。这不是洁癖：
`lab/__init__.py` 是**每个** `import lab.xxx` 的第一步，而
`scripts/build_wheel.sh` 会跑 `python -c "import lab.paths"` 只为了读一个
常量名。如果在模块顶层 import 子命令，那条命令会连带加载 FastAPI、
SQLAlchemy、uvicorn 全套（实测从 0.1 秒变成 1.4 秒），
`lab --help` 也会跟着变慢。放在函数里的代价是每个命令一行 import。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable

#: 子命令名 -> 实现模块的相对路径。分发时才 import。
_COMMAND_MODULES = {
    "serve": ("lab.app.serve", "run_serve"),
    "init": ("lab.app.init", "run_init"),
    "doctor": ("lab.app.doctor", "run_doctor"),
    "audit": ("lab.app.audit", "run_audit"),
    "audit-stats": ("lab.app.audit", "run_audit_stats"),
}


def _resolve(command: str) -> Callable[[argparse.Namespace], int]:
    """按命令名拿到 `run_xxx(args) -> int`。"""
    import importlib

    module_name, attr = _COMMAND_MODULES[command]
    module = importlib.import_module(module_name)
    func: Callable[[argparse.Namespace], int] = getattr(module, attr)
    return func


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lab",
        description="LLM App Lab —— 本地一键跑起来的多 provider LLM 应用。",
        epilog=(
            "第一次用：lab init 建数据目录和配置文件，编辑 .env 填入 API Key，再 lab serve。"
            " 出问题先跑 lab doctor。"
        ),
    )
    # `lab --version`：`doctor` 的兜底文案里让用户「把上面这行连同 lab --version
    # 一起反馈」，但这条命令原来根本不存在（只有 -h 和子命令），照做的用户会
    # 拿到那句 `the following arguments are required: <命令>` —— 报错本身还
    # 挺好，只是它不该出现在「照文档操作」的路径上。
    #
    # `action="version"` 在 `required=True` 的子命令解析器下仍然有效：argparse
    # 遇到它立刻打印并 SystemExit(0)，不会走到「缺子命令」那一步。版本号从
    # `lab.version` 现取而不是写死，见那个模块的头注释。
    from lab.version import version_string

    parser.add_argument(
        "--version",
        action="version",
        version=version_string(),
        help="打印版本号后退出",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="<命令>")

    # ---------------------------------------------------------------- serve
    serve = sub.add_parser(
        "serve",
        help="启动 Web 服务和数据库",
        description="启动 Web 服务和数据库，就绪后自动打开浏览器。",
    )
    serve.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    serve.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    serve.add_argument(
        "--no-browser",
        action="store_true",
        help="不自动打开浏览器",
    )
    serve.add_argument(
        "--no-db",
        action="store_true",
        help="不启动数据库，以纯聊天模式运行（知识库/检索/问答不可用）",
    )
    serve.add_argument(
        "--reload",
        action="store_true",
        help="代码变更自动重载（开发用；Windows 上会慢一些）",
    )

    # ---------------------------------------------------------------- init
    init = sub.add_parser(
        "init",
        help="初始化数据目录和配置文件",
        description="建数据目录、生成 .env 模板、把数据库迁移到最新版本。可重复执行。",
    )
    init.add_argument(
        "--data-dir",
        default=None,
        metavar="PATH",
        help="数据目录（默认用平台默认位置；等于设置 LAB_DATA_DIR）",
    )
    init.add_argument(
        "--no-migrate",
        action="store_true",
        help="只建目录和配置，不连数据库跑迁移",
    )

    # ---------------------------------------------------------------- doctor
    doctor = sub.add_parser(
        "doctor",
        help="诊断环境问题",
        description="逐项检查运行所需的条件，指出哪一项不满足、该怎么修。",
    )
    doctor.add_argument(
        "--port",
        type=int,
        default=8000,
        help="要检查可用性的端口（默认 8000）",
    )

    # ---------------------------------------------------------------- audit
    audit_parser = sub.add_parser(
        "audit",
        help="查审计日志（谁在什么时候动了什么）",
        description=(
            "按动作/结局/目标筛选审计记录。审计库在数据目录下的 audit.sqlite3，不需要服务在跑。"
        ),
    )
    audit_parser.add_argument(
        "--action",
        default=None,
        choices=[
            "tool.call",
            "approval.request",
            "approval.decide",
            "config.change",
            "document.change",
            "sandbox.run",
        ],
        help="只看某个动作",
    )
    audit_parser.add_argument(
        "--outcome",
        default=None,
        choices=["ok", "denied", "failed"],
        help="只看某个结局",
    )
    audit_parser.add_argument(
        "--target",
        default=None,
        metavar="TEXT",
        help="只看目标里含这段文字的记录（文件路径、工具名等）",
    )
    audit_parser.add_argument(
        "--limit",
        type=int,
        default=50,
        metavar="N",
        help="最多显示多少条（默认 50，上限 500）",
    )

    # ---------------------------------------------------------- audit-stats
    sub.add_parser(
        "audit-stats",
        help="审计的按动作计数",
        description="各动作分别有多少条记录。",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    func = _resolve(str(args.command))
    # 处理函数理论上返回 int（mypy 也这么约束），但漏写 `return` 会得到 None，
    # 那样 `int(None)` 会抛 TypeError —— 用户看到的是「程序崩了」而不是
    # 那条命令本来要报告的问题。当成成功更安全：真正的失败都由命令自己
    # 用 `out.error()` 说清，不需要靠退出码兜。
    result = func(args)
    return 0 if result is None else int(result)


__all__ = ["main"]


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

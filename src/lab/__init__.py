"""`lab` 应用入口：argparse 分发 serve / init / doctor / audit。

子命令在分发时才 import：顶层 import 会把 FastAPI/SQLAlchemy/uvicorn 拖进 `lab --help`。"""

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
    # `lab --version`：doctor 的兜底文案让用户反馈时带上它；action="version" 在
    # required=True 的子命令下也会先打印并退出，版本号从 lab.version 现取。
    from lab.version import version_string

    parser.add_argument(
        "--version",
        action="version",
        version=version_string(),
        help="打印版本号后退出",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="<命令>")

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
    # 漏写 return 会得到 None：当成成功（int(None) 会崩，真正的失败由命令自己报告退出码）。
    result = func(args)
    return 0 if result is None else int(result)


__all__ = ["main"]


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

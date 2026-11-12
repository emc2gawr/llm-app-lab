"""W8-A3：`lab` 命令入口（`src/lab/__init__.py`）的契约。

这个文件是用户和整个应用的唯一接口，所以三件事必须钉住：

1. **`lab --help` / `lab serve --help` 等四个 help 都能出** —— 这是「能发现命令」
   的全部依据；argparse 里少写一个 `help=`，用户就永远不知道那个选项存在。
2. **子命令是延迟 import 的**：`import lab` 本身不能连带加载 FastAPI / SQLAlchemy /
   uvicorn。实测差 14 倍（0.1s vs 1.4s），而 `lab --help` 要立刻出。
3. **`main()` 返回 int**：控制台脚本的返回值就是退出码，`lab doctor` 靠它
   在 `lab doctor && lab serve` 里阻断后续命令。
"""

from __future__ import annotations

import argparse
import sys

import pytest

import lab

# ---------------------------------------------------------------- parser


def test_parser_requires_a_subcommand() -> None:
    """不带子命令时 argparse 报错退出（SystemExit 2），而不是静默什么都不做。"""
    parser = lab._build_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args([])
    assert excinfo.value.code == 2


@pytest.mark.parametrize("command", ["serve", "init", "doctor"])
def test_all_commands_are_registered(command: str) -> None:
    parser = lab._build_parser()
    args = parser.parse_args([command])
    assert args.command == command


def test_unknown_command_is_rejected_by_the_parser() -> None:
    """用户敲错命令名时 argparse 报用法错误并退出 2 —— 不是 KeyError 堆栈。"""
    with pytest.raises(SystemExit) as excinfo:
        lab.main(["nonsense"])
    assert excinfo.value.code == 2


def test_serve_defaults() -> None:
    parser = lab._build_parser()
    args = parser.parse_args(["serve"])
    assert args.host == "127.0.0.1"
    assert args.port == 8000
    assert args.no_browser is False
    assert args.no_db is False
    assert args.reload is False


def test_serve_flags() -> None:
    parser = lab._build_parser()
    args = parser.parse_args(
        ["serve", "--host", "0.0.0.0", "--port", "9001", "--no-browser", "--no-db", "--reload"]
    )
    assert args.host == "0.0.0.0"
    assert args.port == 9001
    assert args.no_browser is True
    assert args.no_db is True
    assert args.reload is True


def test_init_defaults_and_flags() -> None:
    parser = lab._build_parser()
    plain = parser.parse_args(["init"])
    assert plain.data_dir is None
    assert plain.no_migrate is False

    custom = parser.parse_args(["init", "--data-dir", "/tmp/x", "--no-migrate"])
    assert custom.data_dir == "/tmp/x"
    assert custom.no_migrate is True


def test_doctor_port_flag() -> None:
    parser = lab._build_parser()
    assert parser.parse_args(["doctor"]).port == 8000
    assert parser.parse_args(["doctor", "--port", "9100"]).port == 9100


@pytest.mark.parametrize(
    "argv",
    [["--help"], ["serve", "--help"], ["init", "--help"], ["doctor", "--help"]],
)
def test_every_help_is_available(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    """文档验收项：「四个 `--help` 都能出」。

    这不只是「不崩」—— help 里必须能看到关键选项，否则用户无从发现它们。
    """
    parser = lab._build_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(argv)
    assert excinfo.value.code == 0
    text = capsys.readouterr().out
    assert text.strip()


def test_serve_help_mentions_important_flags(capsys: pytest.CaptureFixture[str]) -> None:
    """`--no-db` 是纯聊天模式的唯一入口，help 里看不到它等于这个功能不存在。"""
    parser = lab._build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["serve", "--help"])
    text = capsys.readouterr().out
    for flag in ("--host", "--port", "--no-browser", "--no-db", "--reload"):
        assert flag in text


def test_init_help_mentions_data_dir(capsys: pytest.CaptureFixture[str]) -> None:
    parser = lab._build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["init", "--help"])
    text = capsys.readouterr().out
    assert "--data-dir" in text
    assert "--no-migrate" in text


# ---------------------------------------------------------------- 延迟 import


def test_import_lab_does_not_load_heavy_dependencies() -> None:
    """`import lab` 不能连带加载 FastAPI / uvicorn / SQLAlchemy。

    实测：顶层 import 时 `python -c "import lab"` 要 1.4s，延迟 import 后 0.1s。
    `lab --help` 是用户的第一条命令，这个差距直接决定「像不像一个应用」。

    **必须在子进程里验**。第一版直接查本进程的 `sys.modules`，于是这条测试
    的结果取决于它跑在哪个测试之后 —— 同一进程里前面只要有任何一个用例
    加载过 uvicorn（比如 `test_app_serve` 测 reload 配置），这里就假红；
    反过来把它排到最前面又可能假绿。子进程是唯一稳定的判据，
    而且它测的正是真实场景：全新解释器里 `import lab`。
    """
    import subprocess

    code = "import sys, lab; print(','.join(sorted(m for m in sys.modules if m.split('.')[0] in {'fastapi','uvicorn','sqlalchemy','alembic','psycopg'})))"
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert completed.stdout.strip() == "", (
        f"import lab 连带加载了重依赖：{completed.stdout.strip()}"
    )


def test_resolve_imports_the_right_module() -> None:
    func = lab._resolve("serve")
    assert callable(func)
    assert "fastapi" in sys.modules  # serve 会连带加载 app 栈，这是预期的


def test_resolve_doctor_and_init() -> None:
    assert callable(lab._resolve("doctor"))
    assert callable(lab._resolve("init"))


def test_resolve_raises_key_error_for_unknown_command() -> None:
    """非法命令名到不了这里：argparse 的 subparsers 已经拦住了。

    所以 `_resolve` 收到未知名字属于**编程错误**（`_COMMAND_MODULES` 和
    `_build_parser()` 不同步），直接 KeyError 比假装优雅更好 ——
    它在开发期就炸，而不是在用户机器上打一句看不懂的话。
    这条测试把这个契约钉住：以后若有人给 `_resolve` 加「优雅处理」，
    就该先想清楚为什么。
    """
    with pytest.raises(KeyError):
        lab._resolve("nonsense")


# ---------------------------------------------------------------- main


def test_main_dispatches_and_returns_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`main()` 必须返回 int：控制台脚本的返回值就是进程退出码。"""
    calls: list[str] = []

    def fake(command: str) -> object:
        def run(_args: argparse.Namespace) -> int:
            calls.append(command)
            return 7

        return run

    monkeypatch.setattr(lab, "_resolve", fake)
    assert lab.main(["doctor"]) == 7
    assert calls == ["doctor"]


def test_main_passes_argv_through(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[argparse.Namespace] = []

    def handler(args: argparse.Namespace) -> int:
        seen.append(args)
        return 0

    def fake(_command: str) -> object:
        return handler

    monkeypatch.setattr(lab, "_resolve", fake)
    lab.main(["serve", "--port", "9123", "--no-db"])
    assert seen[0].port == 9123
    assert seen[0].no_db is True


def test_main_accepts_none_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    """`main()` 不带参数时读 `sys.argv` —— 控制台脚本入口就是这么被调的。"""
    monkeypatch.setattr(sys, "argv", ["lab", "doctor"])
    monkeypatch.setattr(lab, "_resolve", lambda _c: lambda _a: 0)
    assert lab.main() == 0


def test_main_zero_when_handler_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """处理器返回 None 时退出码是 0（不是 TypeError）。

    `lab init` 这类命令里，忘了 `return 0` 是很容易犯的错，不该变成崩溃。
    """
    monkeypatch.setattr(lab, "_resolve", lambda _c: lambda _a: None)
    assert lab.main(["init"]) == 0

"""W8-A3：`lab.app.output` 的终端输出约定。

为什么这个文件值得存在：这些函数唯一的产出就是**文本**，而文本正是用户判断
「程序成功了还是失败了」的唯一依据。三种失效都能被这里拦住：

1. ✓/✗ 印错 -> 用户把失败读成成功；
2. 错误信息写去 stdout -> `lab doctor > /dev/null` 或 `| tee` 时问题消失；
3. 缩进塌掉 -> 多行建议看起来像独立结论，而不是属于上面那条失败的说明。
"""

from __future__ import annotations

import pytest

from lab.app import output as out


def test_head_separates_sections_with_a_blank_line(capsys: pytest.CaptureFixture[str]) -> None:
    """节标题前必须空一行，否则它会和上一节的最后一条输出粘成一行。"""
    out.head("环境诊断")
    assert capsys.readouterr().out == "\n环境诊断\n"


def test_ok_and_fail_use_distinguishable_marks(capsys: pytest.CaptureFixture[str]) -> None:
    """✓ 和 ✗ 不能是同一个字符 —— 这是整份报告可读性的下限。"""
    out.ok("数据目录")
    out.fail("配置文件")
    captured = capsys.readouterr().out
    assert f"{out.MARK_OK} 数据目录" in captured
    assert f"{out.MARK_FAIL} 配置文件" in captured
    assert out.MARK_OK != out.MARK_FAIL


def test_info_and_warn_are_also_distinct(capsys: pytest.CaptureFixture[str]) -> None:
    out.info("数据目录已存在")
    out.warn("端口被占用")
    captured = capsys.readouterr().out
    assert f"{out.MARK_INFO} 数据目录已存在" in captured
    assert f"{out.MARK_WARN} 端口被占用" in captured


def test_second_level_indents_two_more_spaces(capsys: pytest.CaptureFixture[str]) -> None:
    """二级项的缩进必须比一级深，否则「子项」看起来像「并列的另一条结论」。"""
    out.ok("一级")
    out.info("二级", level=2)
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("  ")
    assert lines[1].startswith("    ")
    assert len(lines[1]) - len(lines[1].lstrip()) > len(lines[0]) - len(lines[0].lstrip())


def test_multi_level_warn_also_indents(capsys: pytest.CaptureFixture[str]) -> None:
    out.warn("一级", level=2)
    assert capsys.readouterr().out.startswith("    ")


def test_fail_second_level_indents(capsys: pytest.CaptureFixture[str]) -> None:
    out.fail("二级", level=2)
    assert capsys.readouterr().out.startswith("    ")


def test_step_uses_its_own_mark(capsys: pytest.CaptureFixture[str]) -> None:
    """`lab init` 的「下一步」是指令而不是结论，符号要能一眼分开。"""
    out.step("1. 编辑 .env")
    captured = capsys.readouterr().out
    assert captured.strip() == f"{out.MARK_STEP} 1. 编辑 .env"


def test_detail_indents_deeper_than_the_failing_item(capsys: pytest.CaptureFixture[str]) -> None:
    """建议文本必须明显从属于上面那条 ✗，否则会被当成新的一条检查结果。"""
    out.fail("Docker 守护进程：已安装但未运行")
    out.detail(["打开 Docker Desktop", "或用 lab serve --no-db"])
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].lstrip().startswith(out.MARK_FAIL)
    assert lines[1].startswith("      ")
    assert lines[2].startswith("      ")


def test_error_writes_to_stderr_only(capsys: pytest.CaptureFixture[str]) -> None:
    """失败信息不许走 stdout：重定向 stdout 时它必须仍然可见。"""
    out.error("数据目录不存在")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"{out.MARK_FAIL} 数据目录不存在" in captured.err


def test_error_starts_with_a_blank_line(capsys: pytest.CaptureFixture[str]) -> None:
    """致命错误前面空一行，让它在滚动着的日志里跳出来。"""
    out.error("起不来")
    assert capsys.readouterr().err.startswith("\n")


def test_output_never_emits_ansi_escape(capsys: pytest.CaptureFixture[str]) -> None:
    """**刻意不加颜色**：Windows 旧 conhost 会打出乱码，而且重定向到文件后
    转义序列会污染日志。这条测试是那个决定的可执行版本。"""
    out.head("标题")
    out.ok("通过")
    out.fail("失败")
    out.warn("注意")
    out.info("信息")
    out.step("下一步")
    out.detail(["建议"])
    out.error("致命")
    captured = capsys.readouterr()
    assert "\x1b" not in captured.out
    assert "\x1b" not in captured.err


def test_detail_accepts_empty_list(capsys: pytest.CaptureFixture[str]) -> None:
    """没有建议时调用方不必先判空 —— `detail([])` 什么都不打印。"""
    out.detail([])
    assert capsys.readouterr().out == ""

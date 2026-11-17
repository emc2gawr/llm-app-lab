"""`run_code` 工具：装配规则、参数校验、结果呈现、审批与 kind。

和 `test_sandbox.py` 的分工：那边测**隔离层**（真的能隔离吗），这里测**工具层**
（注册表里该不该有它、参数错了给什么、结果怎么拼）。分开的理由是修 bug 时能直接
知道该看哪一半 —— 「模型说没法执行代码」是装配问题，「代码跑起来了但没隔离」是
隔离层问题。

三条容易写错、且写错了不会报错的：

1. `kind` 必须是 `dangerous` 而不是 `write`。写成 `write` 会让 D5 的调用分布统计
   把它归到"改文件"里，而它是唯一一个「模型输出直接变成宿主指令」的工具。
2. 没配工作目录时**不能注册**。注册了模型会一直调它、一直拿到「工作目录不存在」，
   然后向用户解释一个它解决不了的问题。
3. `needs_approval` 必须是 True。它会执行模型写的任意代码，不能只靠隔离。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from lab.agent import sandbox
from lab.agent.tools import ToolRegistry, build_default_registry

_OPEN_TIER = sandbox.available_tier(refresh=True)
_needs_tier = pytest.mark.skipif(_OPEN_TIER is None, reason="这台机器上没有可用的隔离机制")


def _invoke(registry: ToolRegistry, **arguments: Any) -> Any:
    return asyncio.run(registry.invoke("run_code", json.dumps(arguments)))


# --------------------------------------------------------------------- 装配


def test_run_code_absent_without_a_workspace() -> None:
    """没配工作目录就不注册 —— 和六个文件工具同一条规则。"""
    assert "run_code" not in build_default_registry().names()


def test_run_code_present_with_a_workspace(tmp_path: Path) -> None:
    names = build_default_registry(file_root=tmp_path).names()
    if _OPEN_TIER is None:
        # 这台机器压根没法隔离：注册它只会给模型一个永远失败的按钮
        assert "run_code" not in names
    else:
        assert "run_code" in names


def test_run_code_kind_is_dangerous(tmp_path: Path) -> None:
    """`dangerous` 这个等级在 `ToolKind` 里留了整整两周，就是给它用的。"""
    if _OPEN_TIER is None:
        pytest.skip("没有可用隔离")
    registry = build_default_registry(file_root=tmp_path)
    assert registry.kinds()["run_code"] == "dangerous"


def test_run_code_needs_approval(tmp_path: Path) -> None:
    if _OPEN_TIER is None:
        pytest.skip("没有可用隔离")
    registry = build_default_registry(file_root=tmp_path)
    assert registry.needs_approval("run_code") is True


def test_run_code_timeout_covers_the_inner_budget(tmp_path: Path) -> None:
    """工具自己的超时必须比它允许的 `timeout_s` 大。

    相等的话，内层还没到时限外层就先杀掉了，模型永远拿不到「执行超时」这个明确
    结果，只会看到「工具超时」——前者能自己调小 timeout_s 重试，后者不能。
    """
    if _OPEN_TIER is None:
        pytest.skip("没有可用隔离")
    registry = build_default_registry(file_root=tmp_path)
    declared = registry.timeout_for("run_code", 0.0)
    assert declared > sandbox.MAX_TIMEOUT_S


def test_run_code_description_explains_both_modes(tmp_path: Path) -> None:
    """描述是模型唯一的说明书：`code` 和 `path` 两种用法都必须写清。"""
    if _OPEN_TIER is None:
        pytest.skip("没有可用隔离")
    spec = build_default_registry(file_root=tmp_path).get("run_code")
    assert "code" in spec.description
    assert "path" in spec.description
    assert "workdir" in spec.description.lower() or "工作目录" in spec.description


# ----------------------------------------------------------------- 参数校验


def test_requires_code_or_path(tmp_path: Path) -> None:
    if _OPEN_TIER is None:
        pytest.skip("没有可用隔离")
    result = _invoke(build_default_registry(file_root=tmp_path))
    assert result.ok is False
    assert "至少要给一个" in (result.error or "")


def test_rejects_both_code_and_path(tmp_path: Path) -> None:
    if _OPEN_TIER is None:
        pytest.skip("没有可用隔离")
    result = _invoke(build_default_registry(file_root=tmp_path), code="print(1)", path="a.py")
    assert result.ok is False
    assert "只能给一个" in (result.error or "")


@pytest.mark.parametrize("bad", [0, -1, sandbox.MAX_TIMEOUT_S + 1, 9999])
def test_rejects_out_of_range_timeout(tmp_path: Path, bad: float) -> None:
    if _OPEN_TIER is None:
        pytest.skip("没有可用隔离")
    result = _invoke(build_default_registry(file_root=tmp_path), code="print(1)", timeout_s=bad)
    assert result.ok is False
    assert "timeout_s" in (result.error or "")


def test_unsupported_language_is_a_clean_error(tmp_path: Path) -> None:
    if _OPEN_TIER is None:
        pytest.skip("没有可用隔离")
    result = _invoke(build_default_registry(file_root=tmp_path), language="ruby", code="puts 1")
    assert result.ok is False
    assert "不支持的语言" in (result.error or "")


def test_path_escape_reports_the_real_reason(tmp_path: Path) -> None:
    """越界要报「不在工作目录内」。报成「推断不出语言」会让模型加个参数再来一轮。"""
    if _OPEN_TIER is None:
        pytest.skip("没有可用隔离")
    result = _invoke(build_default_registry(file_root=tmp_path), path="../../../etc/passwd")
    assert result.ok is False
    assert "不在工作目录" in (result.error or "")


# ----------------------------------------------------------------- 结果呈现


@_needs_tier
def test_success_content_has_exit_code_first(tmp_path: Path) -> None:
    """退出码必须在最前面 —— 模型判断成败看它，埋在末尾就会被输出冲掉。"""
    result = _invoke(
        build_default_registry(file_root=tmp_path), language="python", code="print('hi')"
    )
    assert result.ok is True
    assert result.content.startswith("退出码：0")
    assert "hi" in result.content


@_needs_tier
def test_failure_sets_ok_false_and_a_short_error(tmp_path: Path) -> None:
    """`error` 会进 UI 的失败条，必须短；完整 traceback 在 `content` 里。"""
    result = _invoke(
        build_default_registry(file_root=tmp_path),
        language="python",
        code="a = 1\nprint(undefined_name)\n",
    )
    assert result.ok is False
    error = result.error or ""
    assert error.startswith("退出码 1")
    assert "NameError" in error
    assert len(error.splitlines()) == 1  # 只有一行
    assert "Traceback" in result.content  # 完整信息在 content


@_needs_tier
def test_result_data_records_the_tier(tmp_path: Path) -> None:
    """结果里必须写明**实际用了哪一层** —— 用户有权知道隔离强度。"""
    result = _invoke(build_default_registry(file_root=tmp_path), language="python", code="print(1)")
    assert result.data is not None
    assert result.data["sandbox"] == _OPEN_TIER
    assert result.data["exit_code"] == 0
    assert result.data["timed_out"] is False


@_needs_tier
def test_stdout_and_stderr_are_labelled(tmp_path: Path) -> None:
    result = _invoke(
        build_default_registry(file_root=tmp_path),
        language="python",
        code="import sys\nprint('out')\nprint('err', file=sys.stderr)\n",
    )
    assert "stderr：" in result.content
    assert "stdout：" in result.content
    # stderr 排在 stdout 前面
    assert result.content.index("stderr：") < result.content.index("stdout：")


@_needs_tier
def test_no_output_is_stated_explicitly(tmp_path: Path) -> None:
    """什么都不打印时要明说，不能留空 —— 空字符串看起来像工具坏了。"""
    result = _invoke(build_default_registry(file_root=tmp_path), language="python", code="pass")
    assert result.ok is True
    assert "没有输出" in result.content


@_needs_tier
def test_timeout_is_reported_as_failure(tmp_path: Path) -> None:
    result = _invoke(
        build_default_registry(file_root=tmp_path),
        language="python",
        code="while True: pass",
        timeout_s=1,
    )
    assert result.ok is False
    assert "超时" in (result.error or "")
    assert result.data is not None
    assert result.data["timed_out"] is True


@_needs_tier
def test_run_writes_visible_to_other_file_tools(tmp_path: Path) -> None:
    """`run_code` 写的文件必须能被 `read_file` 读到 —— 它们共享同一个工作区。"""
    registry = build_default_registry(file_root=tmp_path)
    written = _invoke(
        registry, language="python", code="open('shared.txt','w').write('from-run-code')"
    )
    assert written.ok is True
    read = asyncio.run(registry.invoke("read_file", json.dumps({"path": "shared.txt"})))
    assert "from-run-code" in read.content


@_needs_tier
def test_script_by_path_returns_its_exit_code(tmp_path: Path) -> None:
    """跑已有脚本时退出码必须原样带回 —— 这是「跑测试看红绿」的基础。"""
    (tmp_path / "check.py").write_text("import sys\nprint('ok')\nsys.exit(3)\n")
    result = _invoke(build_default_registry(file_root=tmp_path), path="check.py")
    assert result.ok is False
    assert result.data is not None
    assert result.data["exit_code"] == 3
    assert "ok" in result.content


@_needs_tier
def test_generated_code_cannot_read_the_host_home(tmp_path: Path) -> None:
    """宿主家目录里的东西不该对模型写的代码可见。

    bwrap 档靠最小根（`$HOME` 根本没挂进来）；Landlock 档允许读，但 `$HOME`
    被改写成了工作区 —— 两种档位下读 `~/.ssh` 都必须失败。
    """
    result = _invoke(
        build_default_registry(file_root=tmp_path),
        language="python",
        code=(
            "from pathlib import Path\n"
            "p = Path('~/.ssh/id_rsa').expanduser()\n"
            "print('FOUND' if p.exists() else 'missing')\n"
        ),
    )
    assert "FOUND" not in result.content

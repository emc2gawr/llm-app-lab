"""run_code 的隔离执行层：档位探测、命令构造、输出裁剪、fail-closed。

这几条测试的取向和别处不同：**沙箱的 bug 不会自己喊疼**。隔离没生效的后果是
「一切正常工作，只是代码裸跑了」—— 所有功能测试都绿，没有一行日志异常。所以这里
盯的三件事都是「没生效也看不出来」的：

1. **fail-closed**：没有可用隔离时必须拒绝执行，不能悄悄退回裸跑。
2. **参数顺序**：`--tmpfs /tmp` 必须排在所有 ro-bind 之后（否则 `/bin` 都没了），
   路径解析必须排在语言推断之前（否则模型看到的是「推断不出语言」而不是「越界」）。
3. **输出尾部**：traceback 的最后一行才是异常本身，截断必须留尾。

真跑 bwrap / Landlock 的那几条用 `_sandbox_runner` 的探测结果做 skip 条件：
在没装 bwrap、内核也不支持 Landlock 的机器上它们会被跳过，而不是变成一片红。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from lab.agent import _sandbox_runner, sandbox

#: 这台机器上真正能用的档位；`None` 表示两层都没有（那几条真跑测试会 skip）。
_OPEN_TIER = sandbox.available_tier(refresh=True)


# ------------------------------------------------------------------ 基础探测


def test_available_tier_is_none_off_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    """非 Linux 一律没有档位。

    **macOS 是永久不做的**（用户 2026-11-17 明确排除），所以 darwin 必须返回
    `None` 走 fail-closed，而不是"探测失败但试试看"。这条测试把这个决定钉住。
    """
    monkeypatch.setattr(sandbox.sys, "platform", "darwin")
    monkeypatch.setattr(sandbox, "_detected", False)
    assert sandbox.available_tier(refresh=True) is None


def test_available_tier_is_none_on_win32(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox.sys, "platform", "win32")
    monkeypatch.setattr(sandbox, "_detected", False)
    assert sandbox.available_tier(refresh=True) is None


def test_describe_tiers_mentions_the_actual_mechanism() -> None:
    """说明文字里要写清用的是哪一层 —— 用户/模型据此判断隔离强度。"""
    text = sandbox.describe_tiers()
    assert text  # 两层都没有时是「没有可用的隔离机制」，也有内容
    if _OPEN_TIER == "bwrap":
        assert "bwrap" in text
    elif _OPEN_TIER == "landlock":
        assert "Landlock" in text
    else:
        assert "没有可用" in text


def test_refresh_redetects(monkeypatch: pytest.MonkeyPatch) -> None:
    """`refresh=True` 要重新探测，不能被缓存骗过去。

    这条不只是测缓存：`/healthz` 与设置页的「能力探测」都指望它能在装了 bwrap
    之后不用重启就发现变化。
    """
    monkeypatch.setattr(sandbox, "_detected", "bwrap")
    assert sandbox.available_tier() == "bwrap"  # 缓存命中
    assert sandbox.available_tier(refresh=True) == _OPEN_TIER  # 重新探测


# --------------------------------------------------------------- 语言与解释器


def test_language_inferred_from_extension() -> None:
    assert sandbox._language_for("a/b/c.py", "") == "python"
    assert sandbox._language_for("run.sh", "") == "bash"
    assert sandbox._language_for("win.ps1", "") == "pwsh"
    assert sandbox._language_for("x.bash", "") == "bash"


def test_explicit_language_wins_over_extension() -> None:
    """显式传了就用它 —— 模型偶尔会把 python 代码存成 .txt 再跑。"""
    assert sandbox._language_for("notes.txt", "python") == "python"


def test_unknown_extension_needs_explicit_language() -> None:
    with pytest.raises(sandbox.SandboxLanguageError, match="扩展名"):
        sandbox._language_for("script", "")


def test_bare_code_defaults_to_python() -> None:
    """只给代码块（没有 path）时默认 Python。

    这条是实测补的：模型写 `run_code({"code": "print(1+1)"})` 时没有扩展名，
    原实现直接报错，白烧一步加一次审批。代码块里写的几乎总是 Python。
    """
    assert sandbox._language_for("", "") == "python"


def test_path_without_known_extension_still_errors() -> None:
    """有 path 时不套用默认值 —— `.txt` 被静默当 Python 跑会给出误导的报错。"""
    with pytest.raises(sandbox.SandboxLanguageError, match="扩展名"):
        sandbox._language_for("notes.txt", "")


def test_unsupported_language_is_rejected() -> None:
    with pytest.raises(sandbox.SandboxLanguageError, match="不支持的语言"):
        sandbox._language_for("x.py", "ruby")


def test_missing_interpreter_has_a_chinese_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """机器上没有 pwsh 时要明确说没有，而不是抛 `FileNotFoundError`。"""
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: None)
    with pytest.raises(sandbox.SandboxLanguageError, match="pwsh"):
        sandbox._interpreter("pwsh")


def test_interpreter_roots_cover_the_symlink_chain() -> None:
    """venv 的 python 是符号链接，解释器真身目录也必须被授权。

    漏掉它的症状：`execv` 报 `EACCES` 或 `No such file or directory`，而
    `os.path.exists()` 对同一个路径返回 True —— 极难定位（实测踩过一次）。
    """
    roots = sandbox._interpreter_roots()
    assert roots, "至少要有 sys.prefix"
    assert any(Path(p) == Path(sys.prefix) for p in roots)
    # 解释器真身（resolve 之后）的目录也必须在里面
    real = Path(sys.executable).resolve()
    assert any(real.is_relative_to(Path(p)) for p in roots)


# ------------------------------------------------------------------- 命令构造


def _bwrap_index(argv: list[str], flag: str) -> int:
    return argv.index(flag)


def test_tmpfs_comes_before_every_bind(tmp_path: Path) -> None:
    """`--tmpfs /tmp` 必须排在所有绑定**之前**。

    bwrap 按参数顺序应用挂载，**排在 tmpfs 前面的绑定会被它盖掉**。

    这条测试原来断言的正好相反（tmpfs 要在最后），来源是一次误判：当时的探针
    把工作区放在 `/tmp` 下，tmpfs 在前于是抹掉了工作区挂载点，报
    `Can't chdir to /tmp/tmp.xxx`，看起来像「tmpfs 必须最后」。

    装 wheel 时暴露了反面：验收 venv 在 `/tmp/wheelcheck/venv`，解释器就在
    `/tmp` 下，tmpfs 排在所有 ro-bind 之后 → `execvp .../python: No such file
    or directory`。这是最难查的一类 —— **本地能跑、装出来跑不动**，因为开发机
    的 venv 恰好不在 `/tmp`。

    另一头也不能省掉 tmpfs：不给它，`/tmp` 就是宿主的 `/tmp`，沙箱里的代码能
    读到宿主的临时文件。
    """
    argv = sandbox._bwrap_argv(
        workspace=tmp_path,
        command=["/bin/true"],
        tier="bwrap",
        net=False,
        timeout_s=5.0,
    )
    tmpfs_at = _bwrap_index(argv, "--tmpfs")
    assert argv[tmpfs_at + 1] == "/tmp"
    for index, token in enumerate(argv):
        if token in {"--ro-bind", "--bind", "--dev-bind", "--ro-bind-try"}:
            assert index > tmpfs_at, f"{token} 排在了 --tmpfs 之前（会被 tmpfs 盖掉）"


def test_bwrap_binds_the_workspace_writable(tmp_path: Path) -> None:
    argv = sandbox._bwrap_argv(
        workspace=tmp_path, command=["/bin/true"], tier="bwrap", net=False, timeout_s=5.0
    )
    bind_at = _bwrap_index(argv, "--bind")
    assert argv[bind_at + 1] == str(tmp_path)
    assert argv[bind_at + 2] == "/work"


def test_bwrap_unshares_network_by_default(tmp_path: Path) -> None:
    """默认断网。要靠 `--unshare-net`，不是靠"脚本自己别连网"。"""
    argv = sandbox._bwrap_argv(
        workspace=tmp_path, command=["/bin/true"], tier="bwrap", net=False, timeout_s=5.0
    )
    assert "--unshare-net" in argv


def test_bwrap_keeps_network_when_asked(tmp_path: Path) -> None:
    argv = sandbox._bwrap_argv(
        workspace=tmp_path, command=["/bin/true"], tier="bwrap", net=True, timeout_s=5.0
    )
    assert "--unshare-net" not in argv


def test_bwrap_clears_the_environment(tmp_path: Path) -> None:
    """`--clearenv` 必须在 `--setenv` 之前。

    不 clear 的话宿主的环境变量原样带进去：`http_proxy` 会让沙箱里的请求走宿主
    代理（等于绕过了断网的意义），而各种 `LAB_*` 密钥直接泄漏给模型写的代码。
    """
    argv = sandbox._bwrap_argv(
        workspace=tmp_path, command=["/bin/true"], tier="bwrap", net=False, timeout_s=5.0
    )
    clear_at = _bwrap_index(argv, "--clearenv")
    first_setenv = _bwrap_index(argv, "--setenv")
    assert clear_at < first_setenv


def test_runner_argv_passes_no_landlock_under_bwrap(tmp_path: Path) -> None:
    """bwrap 档要让启动器跳过 Landlock —— 两层叠加时路径对不上，会误拒正常写入。"""
    argv = sandbox._runner_argv(
        tier="bwrap",
        workspace=tmp_path,
        command=["/bin/true"],
        timeout_s=5.0,
        net=False,
        inside_bwrap=True,
    )
    assert "--no-landlock" in argv


def test_runner_argv_grants_write_root_under_landlock(tmp_path: Path) -> None:
    argv = sandbox._runner_argv(
        tier="landlock",
        workspace=tmp_path,
        command=["/bin/true"],
        timeout_s=5.0,
        net=False,
        inside_bwrap=False,
    )
    assert "--write-root" in argv
    assert str(tmp_path) in argv
    assert "--no-landlock" not in argv


def test_runner_argv_sets_rlimits(tmp_path: Path) -> None:
    """rlimits 必须两档都带 —— 它们防的是「跑飞」，和隔离强度无关。"""
    for tier in ("bwrap", "landlock"):
        argv = sandbox._runner_argv(
            tier=tier,
            workspace=tmp_path,
            command=["/bin/true"],
            timeout_s=5.0,
            net=False,
            inside_bwrap=tier == "bwrap",
        )
        assert "--cpu" in argv
        assert "--address-space" in argv


def test_target_command_maps_workspace_into_sandbox(tmp_path: Path) -> None:
    """沙箱里工作区挂在 `/work`，命令行上的路径必须换成沙箱内的那个。"""
    script = tmp_path / "sub" / "a.py"
    script.parent.mkdir()
    script.write_text("print(1)\n")

    command = sandbox._target_command(
        language="python",
        code="",
        file_path=str(script),
        workspace=tmp_path,
        inside_bwrap=True,
    )
    assert command[-1] == "/work/sub/a.py"


def test_target_command_uses_dash_c_for_code(tmp_path: Path) -> None:
    command = sandbox._target_command(
        language="python",
        code="print(1)",
        file_path=None,
        workspace=tmp_path,
        inside_bwrap=True,
    )
    assert command[-2] == "-c"
    assert command[-1] == "print(1)"


# ------------------------------------------------------------------- 输出裁剪


def test_short_output_is_untouched() -> None:
    text = "line 1\nline 2"
    assert sandbox._clip_output(text) == (text, False)


def test_long_output_keeps_head_and_tail() -> None:
    """头 + 尾都要留，且中间写明省略了多少行。

    只留头部会得到一个「看起来没报错」的结果 —— traceback 在尾部，模型据此
    得出「跑通了」的结论，比直接报错更糟。
    """
    lines = [f"line {i}" for i in range(1000)]
    text = "\n".join(lines)
    clipped, was_clipped = sandbox._clip_output(text)

    assert was_clipped is True
    assert "line 0" in clipped  # 头
    assert "line 999" in clipped  # 尾
    assert "省略" in clipped
    assert clipped.count("\n") < text.count("\n")


def test_giant_single_line_is_clipped_by_chars() -> None:
    text = "x" * (sandbox.MAX_OUTPUT_CHARS * 2)
    clipped, was_clipped = sandbox._clip_output(text)
    assert was_clipped is True
    assert len(clipped) < len(text)
    assert "省略" in clipped


# ------------------------------------------------------------------- 参数校验


def test_run_requires_code_or_path(tmp_path: Path) -> None:
    with pytest.raises(sandbox.SandboxLanguageError, match="code"):
        sandbox.run(workspace=tmp_path)


def test_run_rejects_missing_workspace(tmp_path: Path) -> None:
    with pytest.raises(sandbox.SandboxUnavailable, match="不存在"):
        sandbox.run(workspace=tmp_path / "nope", language="python", code="print(1)")


def test_run_is_fail_closed_without_any_tier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """两层都没有时必须拒绝执行，且错误里要说明原因。

    这是整个沙箱模块最重要的一条：悄悄退回裸跑的后果是模型写的 `shutil.rmtree`
    直接作用在宿主机上，而所有功能测试依然全绿。
    """
    monkeypatch.setattr(sandbox, "_detected", None)
    with pytest.raises(sandbox.SandboxUnavailable, match="隔离"):
        sandbox.run(workspace=tmp_path, language="python", code="print(1)")


def test_unshare_failure_is_recognised() -> None:
    """unshare 自己报错时要能认出来 —— 那是沙箱不可用，不是脚本失败。"""
    assert (
        sandbox._unshare_failure("unshare: unshare failed: Operation not permitted\n")
        == "unshare: unshare failed: Operation not permitted"
    )
    assert sandbox._unshare_failure("NameError: name 'x' is not defined\n") is None
    assert sandbox._unshare_failure("") is None


def test_landlock_net_request_fails_closed_when_unshare_breaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Landlock 档要断网但 unshare 失败时，必须抛 `SandboxUnavailable` 而不是返回退出码 1。

    这是在容器里会真实发生的场景（内核禁止非特权 user namespace）：不识别的话，
    模型拿到「退出码 1 + 一段它没写过的 unshare 报错」，会去改自己的代码，改多少轮
    都改不对。用假 unshare 脚本模拟 —— 本机是允许 user namespace 的，真环境复现
    不出这个失败。

    注意 `_clean_env` 不继承 `os.environ`（沙箱里不能有宿主代理与密钥），所以不能
    用 `monkeypatch.setenv("PATH", ...)`；要改的是 `_clean_env` 造出来的那份 PATH。
    """
    # 用「内核支持 Landlock 吗」判断，而不是「自动探测选了哪一档」：本机自动探测
    # 选中的是 bwrap，但 `tier="landlock"` 显式指定仍然可用，这条路径必须被真的
    # 跑到 —— 它是 fail-closed 的一部分，skip 掉等于没测。
    if not sys.platform.startswith("linux") or _sandbox_runner.abi_version() < 1:
        pytest.skip("这台机器上没有 Landlock（内核 5.13+ 才有）")

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    fake_unshare = fake_bin / "unshare"
    fake_unshare.write_text(
        "#!/bin/sh\necho 'unshare: unshare failed: Operation not permitted' >&2\nexit 1\n",
        encoding="utf-8",
    )
    fake_unshare.chmod(0o755)

    # 先抓住原函数，再在替身里调它 —— 直接调 `sandbox._clean_env` 会命中被 patch 的
    # 那个替身，无限递归。
    original_env = sandbox._clean_env
    patched_path = f"{fake_bin}:/usr/local/bin:/usr/bin:/bin"

    def fake_env(workspace: Path) -> dict[str, str]:
        return original_env(workspace) | {"PATH": patched_path}

    monkeypatch.setattr(sandbox, "_clean_env", fake_env)

    with pytest.raises(sandbox.SandboxUnavailable, match="unshare"):
        sandbox.run(workspace=tmp_path, language="python", code="print(1)", tier="landlock")


def test_unshare_text_on_a_successful_run_is_not_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """脚本正常退出、只是恰好打了一行 `unshare: …`，不能当成沙箱故障。

    判据里必须有「非零退出」这一条：否则一个打印日志（内容里带 `unshare: `）的脚本
    会随机变成 `SandboxUnavailable`，模型会看到「沙箱不可用」这种完全不相干的报错。

    **这里是假 unshare，不是真 unshare。** 这条要的形状是「stderr 有一行以
    `unshare: ` 开头 + 退出码 0」，不需要真的建出 netns。而真 `unshare -Urn` 依赖
    **非特权 user namespace**，和「内核支持 Landlock」是两件事 —— GitHub Actions 的
    runner 有 Landlock 却禁非特权 userns（`unshare: write failed /proc/self/uid_map:
    Operation not permitted`），真跑会把产品代码**正确**的 fail-closed 行为错报成 bug
    （本机 WSL2 允许 userns，所以本地一直是绿的，CI 从 11-18 起连挂 9 次）。

    假脚本把 `--` 之后的命令行原样 exec 出去，等于告诉内层启动器「netns 已经建好了」：
    它照常进 `--inside-netns` 分支、照常 landlock、照常跑用户脚本。和旁边那条
    `test_landlock_net_request_fails_closed_when_unshare_breaks`（假 unshare 以 1
    退出，验抛异常那半边）正好凑成一对。
    """
    if not sys.platform.startswith("linux") or _sandbox_runner.abi_version() < 1:
        pytest.skip("这台机器上没有 Landlock（内核 5.13+ 才有）")

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    fake_unshare = fake_bin / "unshare"
    # 吃掉真正的 unshare 收到的 "-Urn --"，剩下的原样 exec（= 假装 netns 建好了）。
    # 用循环找 `--` 而不是数位置：将来启动器在 `--` 前面多塞一个 flag 也不会失灵。
    fake_unshare.write_text(
        "#!/bin/sh\n"
        "echo 'unshare: just a log line' >&2\n"
        # 有界循环：万一 `--` 不在参数里，也让子进程报错退出而不是永远 shift 下去。
        'while [ $# -gt 0 ] && [ "$1" != "--" ]; do shift; done\n'
        "if [ $# -gt 0 ]; then shift; fi\n"
        'exec "$@"\n',
        encoding="utf-8",
    )
    fake_unshare.chmod(0o755)

    original_env = sandbox._clean_env

    def fake_env(workspace: Path) -> dict[str, str]:
        env = original_env(workspace)
        return env | {"PATH": f"{fake_bin}:{env['PATH']}"}

    # `_clean_env` 不继承 `os.environ`（沙箱里不能有宿主代理与密钥），所以要改的
    # 是它造出来的那份 PATH。
    monkeypatch.setattr(sandbox, "_clean_env", fake_env)

    run = sandbox.run(
        workspace=tmp_path,
        language="python",
        code='print("from the script")\nprint(7 * 6)\n',
        tier="landlock",
    )
    assert run.ok is True
    assert run.exit_code == 0
    assert "42" in run.stdout
    # 前提校验：那一行真的出现过。否则这条测试会因为「根本没打出来」而在错误的理由上通过。
    assert "unshare: just a log line" in run.stderr


def test_clean_env_drops_host_variables(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """子进程的环境里不能有宿主代理与敏感性变量。"""
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:7897")
    monkeypatch.setenv("LAB_API_TOKEN", "secret")
    env = sandbox._clean_env(tmp_path)
    assert "http_proxy" not in env
    assert "LAB_API_TOKEN" not in env
    assert env["HOME"] == str(tmp_path)


# ------------------------------------------------------- 真跑（按档位 skip）

needs_tier = pytest.mark.skipif(
    _OPEN_TIER is None, reason="这台机器上没有可用的隔离机制（bwrap / Landlock）"
)


@needs_tier
def test_real_python_runs_and_reports_exit_zero(tmp_path: Path) -> None:
    run = sandbox.run(workspace=tmp_path, language="python", code="print(2 + 2)")
    assert run.tier == _OPEN_TIER
    assert run.ok is True
    assert run.exit_code == 0
    assert "4" in run.stdout


@needs_tier
def test_real_failure_keeps_the_traceback_tail(tmp_path: Path) -> None:
    """报错要原样带回，且最后一行是异常本身 —— 模型靠它定位。"""
    run = sandbox.run(workspace=tmp_path, language="python", code="a = 1\nprint(undefined_name)\n")
    assert run.ok is False
    assert run.exit_code == 1
    assert "NameError" in run.stderr
    assert "undefined_name" in run.stderr.splitlines()[-1]


@needs_tier
def test_real_write_lands_in_the_host_workspace(tmp_path: Path) -> None:
    """沙箱里写的文件必须真的落到宿主的工作区 —— 否则模型写的东西用户看不到。"""
    run = sandbox.run(
        workspace=tmp_path,
        language="python",
        code="from pathlib import Path\nPath('made.txt').write_text('hi')",
    )
    assert run.ok is True
    assert (tmp_path / "made.txt").read_text() == "hi"


@needs_tier
def test_real_run_is_networkless_by_default(tmp_path: Path) -> None:
    """默认断网要真能断 —— 这一条决定了「模型写的代码能不能外联」。"""
    run = sandbox.run(
        workspace=tmp_path,
        language="python",
        code=(
            "import socket\n"
            "socket.create_connection(('1.1.1.1', 443), timeout=3)\n"
            "print('connected')\n"
        ),
    )
    assert run.ok is False
    assert "connected" not in run.stdout


@needs_tier
def test_real_bash_works(tmp_path: Path) -> None:
    run = sandbox.run(workspace=tmp_path, language="bash", code="echo hello-bash")
    assert run.ok is True
    assert "hello-bash" in run.stdout


@needs_tier
def test_real_timeout_kills_the_process(tmp_path: Path) -> None:
    run = sandbox.run(workspace=tmp_path, language="python", code="while True: pass", timeout_s=1.0)
    assert run.timed_out is True
    assert run.exit_code is None
    assert run.ok is False


@needs_tier
def test_real_script_file_runs_by_path(tmp_path: Path) -> None:
    (tmp_path / "demo.py").write_text("print('from-file')\n")
    run = sandbox.run(workspace=tmp_path, path="demo.py")
    assert run.ok is True
    assert "from-file" in run.stdout


@needs_tier
def test_real_path_escape_is_refused_before_running(tmp_path: Path) -> None:
    """越界路径要给「不在工作目录内」，而不是别的原因。"""
    from lab.agent.file_tools import FileAccessError

    with pytest.raises(FileAccessError, match="不在工作目录"):
        sandbox.run(workspace=tmp_path, path="../../etc/passwd")

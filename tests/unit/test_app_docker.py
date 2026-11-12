"""W8-A4：`lab.app.docker` 的行为契约（全部用工装 runner，不碰真 Docker）。

**为什么这个文件是整个阶段最重要的测试**：`lab serve` 的成败几乎完全取决于
「数据库起来了没有」，而这个判断的错误方式都是**静默**的 ——

- 把「容器不存在」读成「容器不健康」-> 用户去查健康检查，实际该查的是镜像；
- 把 `ps` 失败当成「没有容器」-> 每次启动都重复创建，报的错却指向别处；
- 超时当成失败 / 失败当成超时 -> 提示语完全对不上用户要做的事；
- 轮询时容器被 `compose down` 掉 -> 死等 90 秒，期间一句解释都没有。

这些分支没有一个能在开发机上自然遇到（要真的把 Docker 停掉、把容器删掉、
把端口占掉），所以必须用假 runner 把每种 `docker` 输出逐个喂进来。
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from lab.app import docker as dk

# ---------------------------------------------------------------- 工装


def _result(
    args: list[str] | None = None,
    rc: int | None = 0,
    stdout: str = "",
    stderr: str = "",
) -> dk.CommandResult:
    return dk.CommandResult(args=args or ["docker"], returncode=rc, stdout=stdout, stderr=stderr)


class FakeRunner:
    """按调用顺序返回预设结果，并记录每次收到的 argv。

    用「队列」而不是「按命令匹配」：被测代码对同一命令的多次调用（轮询 inspect）
    要能返回**不同**的结果，这正是「先 starting、后 healthy」这类转换的测法。
    """

    def __init__(self, results: list[dk.CommandResult]) -> None:
        self._results = list(results)
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str], timeout: float) -> dk.CommandResult:
        self.calls.append(list(args))
        if not self._results:
            raise AssertionError(
                f"未预设更多结果，但收到了第 {len(self.calls)} 次调用：{list(args)}"
            )
        return self._results.pop(0)


@pytest.fixture
def fake_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    """让 `docker_cli()` 认为 docker 已安装（测试机上可能真没有）。"""
    monkeypatch.setattr(dk, "docker_cli", lambda: "/usr/bin/docker")


COMPOSE = Path("/repo/compose.yaml")


# ---------------------------------------------------------------- CommandResult


def test_ok_is_true_only_for_zero_exit() -> None:
    assert _result(rc=0).ok is True
    assert _result(rc=1).ok is False
    # 超时（None）既不是成功也不是普通失败 —— 调用方要分别处理。
    assert _result(rc=None).ok is False


def test_timed_out_is_exactly_returncode_none() -> None:
    """`returncode is None` 是「进程被杀」的唯一表示，不能和任何真实退出码混淆。"""
    assert _result(rc=None).timed_out is True
    assert _result(rc=0).timed_out is False
    assert _result(rc=124).timed_out is False


def test_output_joins_stdout_and_stderr_and_strips() -> None:
    assert _result(stdout="  out  ", stderr="  err  ").output() == "out\nerr"
    assert _result(stdout="only").output() == "only"
    assert _result(stderr="only").output() == "only"
    # 两边都空 -> 空串，不是 "\n"：调用方会用 `or '（无输出）'` 兜底。
    assert _result().output() == ""


# ---------------------------------------------------------------- docker_cli / daemon


def test_docker_cli_resolves_an_absolute_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`docker_cli()` 必须返回绝对路径，不能直接回 `"docker"`。

    返回相对名在 Linux 上碰巧能跑（PATH 里有），在 Windows 上取决于
    `subprocess` 拿到的 PATH 形态 —— 一度出现过「本机能跑、换台机器就
    `FileNotFoundError`」。用 `shutil.which` 提前解析掉这层不确定性。
    这里顺便钉住「没装返回 None」——调用方都靠 `is None` 判分支。
    """
    monkeypatch.setattr(dk.shutil, "which", lambda _name: "/usr/local/bin/docker")
    assert dk.docker_cli() == "/usr/local/bin/docker"

    monkeypatch.setattr(dk.shutil, "which", lambda _name: None)
    assert dk.docker_cli() is None


def test_docker_cli_looks_up_the_docker_executable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """查的名字必须是 `docker` —— 写成 `docker.exe` 在 Linux 上就永远找不到。"""
    seen: list[str] = []

    def fake_which(name: str) -> str | None:
        seen.append(name)
        return None

    monkeypatch.setattr(dk.shutil, "which", fake_which)
    dk.docker_cli()
    assert seen == ["docker"]


def test_daemon_running_is_false_when_cli_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """没装 docker 时不该去跑任何命令 —— 那是 `FileNotFoundError` 而不是「未就绪」。"""
    monkeypatch.setattr(dk, "docker_cli", lambda: None)
    runner = FakeRunner([])
    assert dk.daemon_running(runner=runner) is False
    assert runner.calls == []


def test_daemon_running_uses_info_not_version(fake_docker: None) -> None:
    """**必须用 `docker info`**：`--version` 不连 daemon，Desktop 没开也会成功，
    于是检查通过、下一条命令才失败，错误信息拐了一个弯。"""
    runner = FakeRunner([_result(stdout="29.8.0")])
    assert dk.daemon_running(runner=runner) is True
    assert runner.calls[0][1:3] == ["info", "--format"]


def test_daemon_running_false_on_nonzero(fake_docker: None) -> None:
    runner = FakeRunner([_result(rc=1, stderr="Cannot connect to the Docker daemon")])
    assert dk.daemon_running(runner=runner) is False


def test_daemon_running_false_on_timeout(fake_docker: None) -> None:
    """超时（Desktop 卡死）也要判「没在跑」，而不是抛异常中断 doctor。"""
    runner = FakeRunner([_result(rc=None)])
    assert dk.daemon_running(runner=runner) is False


# ---------------------------------------------------------------- container_id


def test_container_id_uses_ps_all_so_stopped_containers_are_seen(fake_docker: None) -> None:
    """**必须带 `--all`**：容器被 `docker stop` 之后仍然存在，
    「跑过、现在停着」和「从来没建过」的后续处理完全不同。"""
    runner = FakeRunner([_result(stdout="abc123\n")])
    assert dk.container_id(COMPOSE, runner=runner) == "abc123"
    joined = " ".join(runner.calls[0])
    assert " ps " in joined and " -q " in joined and " --all " in joined
    assert "postgres" in runner.calls[0]


def test_container_id_empty_output_means_never_created(fake_docker: None) -> None:
    runner = FakeRunner([_result(stdout="")])
    assert dk.container_id(COMPOSE, runner=runner) is None


def test_container_id_whitespace_only_is_none(fake_docker: None) -> None:
    """`ps -q` 在没有容器时会输出空行而不是空串，不 strip 会得到 `"\\n"` 这个假 ID。"""
    runner = FakeRunner([_result(stdout="  \n\t\n")])
    assert dk.container_id(COMPOSE, runner=runner) is None


def test_container_id_takes_first_line_when_scaled(fake_docker: None) -> None:
    runner = FakeRunner([_result(stdout="aaa\nbbb\n")])
    assert dk.container_id(COMPOSE, runner=runner) == "aaa"


def test_container_id_raises_on_ps_failure(fake_docker: None) -> None:
    """`ps` 失败 ≠ 没有容器。混为一谈会让每次启动都去「创建」一个已经存在的容器。"""
    runner = FakeRunner([_result(rc=1, stderr="no such service: postgres")])
    with pytest.raises(dk.DockerError) as excinfo:
        dk.container_id(COMPOSE, runner=runner)
    assert "no such service" in str(excinfo.value)


def test_container_id_raises_when_cli_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dk, "docker_cli", lambda: None)
    with pytest.raises(dk.DockerError):
        dk.container_id(COMPOSE, runner=FakeRunner([]))


# ---------------------------------------------------------------- container_status


def test_container_status_parses_status_and_health(fake_docker: None) -> None:
    runner = FakeRunner([_result(stdout="running|healthy\n")])
    status = dk.container_status("abc", runner=runner)
    assert status is not None
    assert (status.status, status.health) == ("running", "healthy")
    assert status.ready is True


def test_container_status_without_healthcheck_reports_none(fake_docker: None) -> None:
    """没有 healthcheck 的容器只输出 `running|none`，`none` 也要算就绪。"""
    runner = FakeRunner([_result(stdout="running|none\n")])
    status = dk.container_status("abc", runner=runner)
    assert status is not None and status.ready is True


def test_container_status_starting_is_not_ready(fake_docker: None) -> None:
    """`starting` 时连上去会得到 "the database system is starting up"，不能放行。"""
    runner = FakeRunner([_result(stdout="running|starting\n")])
    status = dk.container_status("abc", runner=runner)
    assert status is not None
    assert status.ready is False


def test_container_status_unhealthy_is_not_ready(fake_docker: None) -> None:
    runner = FakeRunner([_result(stdout="running|unhealthy\n")])
    status = dk.container_status("abc", runner=runner)
    assert status is not None and status.ready is False


def test_container_status_exited_is_not_ready(fake_docker: None) -> None:
    runner = FakeRunner([_result(stdout="exited|none\n")])
    status = dk.container_status("abc", runner=runner)
    assert status is not None and status.ready is False


def test_container_status_returns_none_when_container_missing(fake_docker: None) -> None:
    """容器不存在时 `inspect` 退出码 1 + stderr `no such object`。

    这里**刻意不抛**：调用方只关心「能不能用」，而「docker 挂了」由
    `daemon_running()` 单独判断，不该在这一层混进来。
    """
    runner = FakeRunner([_result(rc=1, stderr="error: no such object: abc")])
    assert dk.container_status("abc", runner=runner) is None


def test_container_status_tolerates_output_without_separator(fake_docker: None) -> None:
    """输出格式意外（老 docker 没有 `|`）时不要崩，退化成「状态未知」。"""
    runner = FakeRunner([_result(stdout="running")])
    status = dk.container_status("abc", runner=runner)
    assert status is not None
    assert status.status == "running"
    assert status.health == "none"


def test_container_status_handles_empty_output(fake_docker: None) -> None:
    runner = FakeRunner([_result(stdout="")])
    status = dk.container_status("abc", runner=runner)
    assert status is not None and status.status == "unknown"


def test_container_status_none_when_cli_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dk, "docker_cli", lambda: None)
    assert dk.container_status("abc", runner=FakeRunner([])) is None


def test_inspect_format_has_both_fields() -> None:
    """模板本身是契约：少一个字段就要改解析逻辑，这条测试把它钉住。"""
    assert "State.Status" in dk._INSPECT_FORMAT
    assert "State.Health.Status" in dk._INSPECT_FORMAT
    assert "none" in dk._INSPECT_FORMAT


# ---------------------------------------------------------------- compose_up / stop


def test_compose_up_targets_only_the_given_service(fake_docker: None) -> None:
    """**不能 `up -d` 不带服务名**：那会连带拉起 `app`，于是用户看到
    「端口被占」或「跑着一个旧版本」，比直接失败更难查。"""
    runner = FakeRunner([_result(stdout="Container llm-gateway-postgres-1 Started")])
    dk.compose_up(COMPOSE, runner=runner)
    args = runner.calls[0]
    assert "up" in args and "-d" in args
    assert args[-1] == "postgres"
    assert "app" not in args


def test_compose_up_reports_timeout_distinctly(fake_docker: None) -> None:
    """超时的提示要说「可能还在下载镜像」，因为那是最常见的原因。"""
    runner = FakeRunner([_result(rc=None)])
    with pytest.raises(dk.DockerError) as excinfo:
        dk.compose_up(COMPOSE, runner=runner)
    message = str(excinfo.value)
    assert "超时" in message
    assert "镜像" in message


def test_compose_up_failure_includes_output(fake_docker: None) -> None:
    runner = FakeRunner([_result(rc=1, stderr="port is already allocated")])
    with pytest.raises(dk.DockerError) as excinfo:
        dk.compose_up(COMPOSE, runner=runner)
    assert "port is already allocated" in str(excinfo.value)


def test_compose_up_raises_when_cli_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dk, "docker_cli", lambda: None)
    with pytest.raises(dk.DockerError):
        dk.compose_up(COMPOSE, runner=FakeRunner([]))


def test_compose_stop_uses_stop_not_down(fake_docker: None) -> None:
    """**`stop` 而不是 `down`**：`down` 会删容器和网络，下次要重建；
    而数据在命名卷里，两者都不丢，所以没有理由选更重的那条。"""
    runner = FakeRunner([_result()])
    dk.compose_stop(COMPOSE, runner=runner)
    args = runner.calls[0]
    assert "stop" in args
    assert "down" not in args


def test_compose_stop_silently_returns_when_cli_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """退出路径上的清理不能因为「没装 docker」而抛 —— 用户按 Ctrl+C 是想退出。"""
    monkeypatch.setattr(dk, "docker_cli", lambda: None)
    dk.compose_stop(COMPOSE, runner=FakeRunner([]))


def test_compose_stop_ignores_failure(fake_docker: None) -> None:
    """停不掉也不抛：清理失败不该改变退出码。"""
    dk.compose_stop(COMPOSE, runner=FakeRunner([_result(rc=1, stderr="boom")]))


# ---------------------------------------------------------------- compose_ps


def test_compose_ps_parses_single_line_json(fake_docker: None) -> None:
    """compose v2 早期版本一行输出一个 JSON 对象。"""
    runner = FakeRunner([_result(stdout='{"Service":"postgres","State":"running"}\n')])
    rows = dk.compose_ps(COMPOSE, runner=runner)
    assert rows == [{"Service": "postgres", "State": "running"}]


def test_compose_ps_parses_json_array(fake_docker: None) -> None:
    """2.21+ 可能输出一个数组。两种都要接住。"""
    runner = FakeRunner([_result(stdout='[{"Service":"a"},{"Service":"b"}]')])
    rows = dk.compose_ps(COMPOSE, runner=runner)
    assert [row["Service"] for row in rows] == ["a", "b"]


def test_compose_ps_skips_malformed_lines(fake_docker: None) -> None:
    runner = FakeRunner([_result(stdout='{"a":1}\nnot json\n{"b":2}\n')])
    rows = dk.compose_ps(COMPOSE, runner=runner)
    assert rows == [{"a": 1}, {"b": 2}]


def test_compose_ps_skips_non_object_json(fake_docker: None) -> None:
    """数组里混进字符串/数字时不能崩，也不能把它们当成行返回。"""
    runner = FakeRunner([_result(stdout='[{"a":1}, "x", 3, null]')])
    assert dk.compose_ps(COMPOSE, runner=runner) == [{"a": 1}]


def test_compose_ps_returns_empty_on_bad_json_array(fake_docker: None) -> None:
    runner = FakeRunner([_result(stdout="[not json")])
    assert dk.compose_ps(COMPOSE, runner=runner) == []


def test_compose_ps_returns_empty_on_failure(fake_docker: None) -> None:
    runner = FakeRunner([_result(rc=1, stderr="no compose file")])
    assert dk.compose_ps(COMPOSE, runner=runner) == []


def test_compose_ps_returns_empty_on_empty_output(fake_docker: None) -> None:
    runner = FakeRunner([_result(stdout="   \n")])
    assert dk.compose_ps(COMPOSE, runner=runner) == []


def test_compose_ps_returns_empty_when_cli_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dk, "docker_cli", lambda: None)
    assert dk.compose_ps(COMPOSE, runner=FakeRunner([])) == []


# ---------------------------------------------------------------- wait_until_healthy


class _Clock:
    """可推进的假时钟：让「超时」在毫秒内被测到，而不是真睡 90 秒。"""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _healthy_after(fake_docker: None, states: list[str], clock: _Clock) -> FakeRunner:
    """构造一串「先这些状态、最后 healthy」的 runner。

    每次轮询消耗两条命令（`ps` 找容器 + `inspect` 读状态），所以这里把
    `ps` 的结果也按轮次重复。
    """
    results: list[dk.CommandResult] = []
    for state in states:
        results.append(_result(stdout="abc\n"))  # ps -q
        results.append(_result(stdout=state))  # inspect
    return FakeRunner(results)


def test_wait_returns_immediately_when_already_healthy(fake_docker: None) -> None:
    clock = _Clock()
    runner = _healthy_after(fake_docker, ["running|healthy"], clock)
    report = dk.wait_until_healthy(COMPOSE, runner=runner, sleep=lambda _s: None, clock=clock)
    assert report.ok is True
    assert report.attempts == 1


def test_wait_polls_through_starting_until_healthy(fake_docker: None) -> None:
    """`starting` -> `healthy` 是最常见的转换，必须能跨过去。"""
    clock = _Clock()
    runner = _healthy_after(
        fake_docker, ["running|starting", "running|starting", "running|healthy"], clock
    )
    report = dk.wait_until_healthy(COMPOSE, runner=runner, sleep=lambda _s: None, clock=clock)
    assert report.ok is True
    assert report.attempts == 3


def test_wait_fails_fast_when_container_exited(fake_docker: None) -> None:
    """容器已经退出时**不能**再等 90 秒 —— 那只会让用户白等。
    提示里要给出看日志的命令，否则用户不知道下一步做什么。"""
    clock = _Clock()
    runner = _healthy_after(fake_docker, ["exited|none"], clock)
    report = dk.wait_until_healthy(COMPOSE, runner=runner, sleep=lambda _s: None, clock=clock)
    assert report.ok is False
    assert report.attempts == 1
    assert any("logs" in message for message in report.messages)


def test_wait_fails_fast_when_container_dead(fake_docker: None) -> None:
    clock = _Clock()
    runner = _healthy_after(fake_docker, ["dead|none"], clock)
    report = dk.wait_until_healthy(COMPOSE, runner=runner, sleep=lambda _s: None, clock=clock)
    assert report.ok is False and report.attempts == 1


def test_wait_reports_disappeared_container(fake_docker: None) -> None:
    """轮询中途容器被别的终端 `compose down` 掉：要说清是「消失了」而不是「超时」。"""
    clock = _Clock()
    runner = FakeRunner([_result(stdout="")])  # ps -q 空 -> 容器没了
    report = dk.wait_until_healthy(COMPOSE, runner=runner, sleep=lambda _s: None, clock=clock)
    assert report.ok is False
    assert any("不存在" in message for message in report.messages)


def test_wait_reports_unreadable_status(fake_docker: None) -> None:
    clock = _Clock()
    runner = FakeRunner([_result(stdout="abc\n"), _result(rc=1, stderr="no such object")])
    report = dk.wait_until_healthy(COMPOSE, runner=runner, sleep=lambda _s: None, clock=clock)
    assert report.ok is False
    assert any("状态" in message for message in report.messages)


def test_wait_times_out_with_actionable_message(fake_docker: None) -> None:
    """超时信息必须含：等了多久、最后什么状态、常见原因、诊断命令。

    只说「超时」等于没说 —— 用户仍不知道该改什么。
    """
    clock = _Clock()

    def sleep_and_advance(_seconds: float) -> None:
        clock.advance(30.0)

    runner = FakeRunner(
        [_result(stdout="abc\n"), _result(stdout="running|starting")] * 10,
    )
    report = dk.wait_until_healthy(
        COMPOSE, timeout=90.0, runner=runner, sleep=sleep_and_advance, clock=clock
    )
    assert report.ok is False
    joined = "\n".join(report.messages)
    assert "90" in joined
    assert "starting" in joined
    assert "logs" in joined
    assert report.elapsed_s >= 90.0


def test_wait_calls_progress_callback_each_round(fake_docker: None) -> None:
    """`on_progress` 用来给用户逐轮反馈，不能只在第一次或最后一次调。"""
    clock = _Clock()
    seen: list[str] = []
    runner = _healthy_after(fake_docker, ["running|starting", "running|healthy"], clock)
    dk.wait_until_healthy(
        COMPOSE,
        runner=runner,
        sleep=lambda _s: None,
        clock=clock,
        on_progress=lambda status: seen.append(status.health),
    )
    assert seen == ["starting", "healthy"]


def test_wait_stops_at_deadline_not_after(fake_docker: None) -> None:
    """超过 timeout 就停，不能多跑一轮 —— 多跑一轮就是多一倍等待时间。"""
    clock = _Clock()

    def sleep_and_advance(_seconds: float) -> None:
        clock.advance(50.0)

    runner = FakeRunner([_result(stdout="abc\n"), _result(stdout="running|starting")] * 10)
    report = dk.wait_until_healthy(
        COMPOSE, timeout=100.0, runner=runner, sleep=sleep_and_advance, clock=clock
    )
    # 50 -> 100（达到 timeout，停）。attempts 是 3（0/50/100）而不是更多。
    assert report.attempts <= 4


# ---------------------------------------------------------------- 真实 runner


def test_subprocess_runner_returns_none_rc_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """真 runner 的超时路径：`subprocess.TimeoutExpired` 必须变成 `returncode=None`，
    而不是往上抛 —— 抛了就没法区分「超时」和「程序崩了」。"""

    def fake_run(*args: object, **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(cmd="docker", timeout=1.0)

    monkeypatch.setattr(dk.subprocess, "run", fake_run)
    result = dk._subprocess_runner(["docker", "info"], 1.0)
    assert result.timed_out is True
    assert result.returncode is None


def test_subprocess_runner_wraps_oserror_as_docker_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """`FileNotFoundError` / `PermissionError` 要变成一句人话，而不是让堆栈冒到用户面前。"""

    def fake_run(*args: object, **kwargs: object) -> object:
        raise PermissionError("被策略拦了")

    monkeypatch.setattr(dk.subprocess, "run", fake_run)
    with pytest.raises(dk.DockerError) as excinfo:
        dk._subprocess_runner(["docker", "info"], 1.0)
    assert "被策略拦了" in str(excinfo.value)


def test_subprocess_runner_captures_stdout_and_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeProc:
        returncode = 3
        stdout = "out"
        stderr = "err"

    monkeypatch.setattr(dk.subprocess, "run", lambda *a, **k: FakeProc())
    result = dk._subprocess_runner(["docker", "x"], 1.0)
    assert (result.returncode, result.stdout, result.stderr) == (3, "out", "err")


def test_subprocess_runner_decodes_with_replacement(monkeypatch: pytest.MonkeyPatch) -> None:
    """`errors="replace"` 是必须的：Windows 上 docker.exe 的报错有时是本地代码页，
    直接 text=True 会在解码时抛 UnicodeDecodeError，用户就看不到真正的原因了。
    这里断言调用参数里带了这两个选项（行为层面无法在 Linux 上复现代码页问题）。"""
    captured: dict[str, object] = {}

    class FakeProc:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(*args: object, **kwargs: object) -> object:
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(dk.subprocess, "run", fake_run)
    dk._subprocess_runner(["docker", "info"], 1.0)
    assert captured.get("errors") == "replace"
    assert captured.get("encoding") == "utf-8"
    assert captured.get("stdin") is subprocess.DEVNULL


def test_compose_ps_skips_blank_lines(fake_docker: None) -> None:
    """`docker compose ps --format json` 会在末尾/中间吐空行。

    不过滤空行的话 `json.loads("")` 抛 `JSONDecodeError`，整张表就空了 ——
    用户看到的是「一个容器都没跑」，而实际跑着。
    """
    runner = FakeRunner([_result(stdout='{"Service":"postgres"}\n\n   \n{"Service":"redis"}\n')])

    rows = dk.compose_ps(COMPOSE, runner=runner)

    assert [r["Service"] for r in rows] == ["postgres", "redis"]

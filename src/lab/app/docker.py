"""W8-A4：Docker / Compose 编排。

这个模块的职责只有一个：**把「数据库该在跑」这件事变成一句可调用的函数，
失败时给一句人能读懂的话**。它不 print、不决定退出码 —— 那些是 `serve.py`
和 `doctor.py` 的事。分开的好处是这一层可以完全用假 runner 测，不需要真的
有 Docker。

三层依赖是刻意隔离的：

    docker.py       只知道「怎么敲 docker、怎么读输出」
    serve.py        只知道「起了就该成功，失败就该带建议退出」
    doctor.py       只知道「逐条检查、逐条报告」

**为什么不用第三方 docker SDK**：`docker` PyPI 包要连 daemon 的 socket，
在 Windows + Docker Desktop + WSL 的组合下比 CLI 更容易出怪问题；而我们要做
的事只有 `info` / `compose up` / `inspect` / `compose stop` 四个，CLI 更稳。

**超时分两层**：`docker_*` 的 every-call timeout（`docker info` 5 秒，
`compose up` 60 秒）+ `wait_until_healthy` 的总超时（默认 90 秒）。前者防
「命令挂死」，后者防「容器起不来但命令自己成功了」。
"""

from __future__ import annotations

import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: compose 里跑数据库的那个服务名。改这个要同步改 `compose.yaml`。
POSTGRES_SERVICE = "postgres"

#: `docker info` 的上限。实测本机 0.7 秒；5 秒还没回来说明 Desktop 在卡。
DAEMON_PROBE_TIMEOUT_S = 5.0

#: `compose up -d` 的上限。冷启动要拉镜像时 60 秒往往不够，但那是**第一次**
#: 才发生的事，用户能接受更长的等待；这里给 120 秒，多出来的时间只在
#: 真正需要下载镜像时才花掉。
COMPOSE_UP_TIMEOUT_S = 120.0

#: 等容器 healthy 的总上限。Docker Desktop 冷启动 30–60 秒 + 容器初始化 5–10 秒，
#: 90 秒能覆盖绝大多数情况，再长用户就该收到一条可操作的建议而不是继续等。
HEALTH_TIMEOUT_S = 90.0

#: 轮询间隔。1 秒足够（healthcheck 本身是 5 秒一次），再密只是白耗 CPU。
HEALTH_POLL_INTERVAL_S = 1.0


class DockerError(RuntimeError):
    """docker 调用失败。`str(exc)` 一定是**能直接打给用户看**的一句话。"""


@dataclass(frozen=True)
class CommandResult:
    """一次外部命令的结果。

    `returncode` 用 `None` 表示**超时**（进程被杀，没有退出码）。这和「失败」
    是两件事：超时要说「卡住了」，失败要说「报了什么错」。
    """

    args: list[str]
    returncode: int | None
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def timed_out(self) -> bool:
        return self.returncode is None

    def output(self) -> str:
        """stdout + stderr 合起来，去掉首尾空白 —— 用来塞进错误信息。"""
        return "\n".join(part.strip() for part in (self.stdout, self.stderr) if part.strip())


#: `runner(args, timeout) -> CommandResult`。测试注入假实现，生产用 subprocess。
Runner = Callable[[Sequence[str], float], CommandResult]


def _subprocess_runner(args: Sequence[str], timeout: float) -> CommandResult:
    """真的去跑命令。

    `errors="replace"` 是必须的：Windows 上 docker.exe 的报错偶尔是本地代码页，
    直接 `text=True` 会在解码时抛 `UnicodeDecodeError` —— 报错信息变成一行
    「解码失败」，用户完全看不到真正的原因（比如端口被占）。
    """
    argv = list(args)
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return CommandResult(args=argv, returncode=None)
    except OSError as exc:
        # FileNotFoundError / PermissionError 都走这里。CLI 是否存在由
        # `docker_cli()` 提前判，能到这里说明是别的 I/O 问题（比如被策略拦）。
        raise DockerError(f"执行 {argv[0]} 失败：{exc}") from exc
    return CommandResult(
        args=argv,
        returncode=proc.returncode,
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
    )


def _run(args: Sequence[str], timeout: float, runner: Runner | None) -> CommandResult:
    return (runner or _subprocess_runner)(args, timeout)


# ---------------------------------------------------------------- 前置探测


def docker_cli() -> str | None:
    """docker CLI 的绝对路径；没装返回 `None`。

    `shutil.which` 而不是硬写 `docker`：Windows 上 `subprocess` 找不找得到
    `docker.exe` 取决于 PATH 的具体形式，先解析成绝对路径更可控，也方便
    错误信息里说清楚「用的哪个 docker」。
    """
    return shutil.which("docker")


def daemon_running(
    *, timeout: float = DAEMON_PROBE_TIMEOUT_S, runner: Runner | None = None
) -> bool:
    """`docker info` 能不能在超时内成功返回 —— 也就是「Desktop 开没开」。

    **不能用 `docker --version`**：那个不连 daemon，Desktop 没开也会成功，
    于是检查通过、下一条命令才失败，错误信息就拐了一个弯。
    """
    cli = docker_cli()
    if cli is None:
        return False
    result = _run([cli, "info", "--format", "{{.ServerVersion}}"], timeout, runner)
    return result.ok


# ---------------------------------------------------------------- 容器状态


@dataclass(frozen=True)
class ContainerStatus:
    """`docker inspect` 里我们关心的两个字段。"""

    #: created / running / paused / restarting / exited / dead
    status: str
    #: healthy / unhealthy / starting / none（没有 healthcheck 时是 none）
    health: str

    @property
    def ready(self) -> bool:
        """可用的判定：跑着，并且要么健康、要么根本没有 healthcheck。

        `starting` 不算就绪 —— postgres 在初始化数据目录时就是 starting，
        这时候连上去会得到 "the database system is starting up"。
        """
        if self.status != "running":
            return False
        return self.health in ("healthy", "none")


#: `docker inspect` 的输出模板。用一个 `|` 分隔两个字段，比 `--format json`
#: 好解析（后者字段名多、嵌套深，且不同 docker 版本会加字段）。
_INSPECT_FORMAT = (
    "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}"
)


def container_id(
    compose: Path, service: str = POSTGRES_SERVICE, *, runner: Runner | None = None
) -> str | None:
    """compose 项目里某个服务的容器 ID；不存在返回 `None`。

    用 `ps -q --all`（带 `--all`）：容器被 `docker stop` 之后仍然存在于
    `--all` 里，这样「用户上次跑过、这次只是停着」和「从来没建过」能区分开 ——
    前者重新 `up` 就行，后者才是第一次拉镜像。
    """
    cli = docker_cli()
    if cli is None:
        raise DockerError("未检测到 docker 命令。")
    result = _run(
        [cli, "compose", "-f", str(compose), "ps", "-q", "--all", service],
        DAEMON_PROBE_TIMEOUT_S,
        runner,
    )
    if not result.ok:
        # `ps` 失败通常意味着 compose 文件读不了或 serivce 名写错，不是「没有容器」。
        raise DockerError(f"读取 {service} 容器状态失败：{result.output() or '（无输出）'}")
    # 输出可能有多行（理论上 service 只有一个副本，但 `--scale` 时不是）。
    first = result.stdout.strip().splitlines()
    return first[0].strip() if first and first[0].strip() else None


def container_status(container: str, *, runner: Runner | None = None) -> ContainerStatus | None:
    """读容器状态；容器不存在返回 `None`。

    这里刻意**不抛异常**：`inspect` 在容器不存在时退出码是 1、stderr 是
    `error: no such object: ...`，和「docker 挂了」的失败长得一样。调用方
    通常只关心「能不能用」，把两种情况都收敛成 `None` 更省事；
    判断 daemon 是否活着是 `daemon_running()` 的职责，不在这里重复。
    """
    cli = docker_cli()
    if cli is None:
        return None
    result = _run(
        [cli, "inspect", "--format", _INSPECT_FORMAT, container], DAEMON_PROBE_TIMEOUT_S, runner
    )
    if not result.ok:
        return None
    text = result.stdout.strip()
    if "|" not in text:
        return ContainerStatus(status=text or "unknown", health="none")
    status, _, health = text.partition("|")
    return ContainerStatus(status=status.strip(), health=health.strip() or "none")


def compose_up(
    compose: Path, service: str = POSTGRES_SERVICE, *, runner: Runner | None = None
) -> None:
    """`docker compose up -d <service>`。**只起一个服务，不动 app。**

    不能写 `docker compose up -d`（不带服务名）：那会把 `app` 也拉起来，
    而 app 的镜像要么不存在、要么是上一版 —— 用户会看到「端口被占」
    或者「跑着一个旧版本」，比直接失败更难查。
    """
    cli = docker_cli()
    if cli is None:
        raise DockerError("未检测到 docker 命令。")
    result = _run(
        [cli, "compose", "-f", str(compose), "up", "-d", service],
        COMPOSE_UP_TIMEOUT_S,
        runner,
    )
    if result.timed_out:
        raise DockerError(
            f"启动 {service} 超时（超过 {COMPOSE_UP_TIMEOUT_S:.0f} 秒）。"
            "如果是第一次运行，可能还在下载镜像，可以手动跑一次看进度："
            f"docker compose -f {compose} up -d {service}"
        )
    if not result.ok:
        raise DockerError(f"启动 {service} 失败：{result.output() or '（无输出）'}")


def compose_stop(
    compose: Path, service: str = POSTGRES_SERVICE, *, runner: Runner | None = None
) -> None:
    """`docker compose stop <service>`。

    用 `stop` 而不是 `down`：`down` 会删除容器和网络（保留卷），下次启动
    要重建；`stop` 只是停下，下次 `up -d` 秒起。数据在命名卷里，两者都不丢。
    """
    cli = docker_cli()
    if cli is None:
        return
    _run([cli, "compose", "-f", str(compose), "stop", service], COMPOSE_UP_TIMEOUT_S, runner)


def compose_ps(compose: Path, *, runner: Runner | None = None) -> list[dict[str, Any]]:
    """`docker compose ps --format json`，给 `lab doctor` 报容器状态用。

    输出可能是「一行一个 JSON」也可能是「一个 JSON 数组」，取决于 compose
    版本（v2 早期是前者，2.21+ 后者也可能是数组）。两种都接住。
    """
    import json

    cli = docker_cli()
    if cli is None:
        return []
    result = _run(
        [cli, "compose", "-f", str(compose), "ps", "--format", "json"],
        DAEMON_PROBE_TIMEOUT_S,
        runner,
    )
    if not result.ok:
        return []
    text = result.stdout.strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return []
        return [item for item in parsed if isinstance(item, dict)]
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


# ---------------------------------------------------------------- 等待就绪


@dataclass
class WaitReport:
    """等 healthy 的结果，用于给出**分情况**的建议。"""

    ok: bool
    #: 最后一轮看到的状态，便于把「一直 starting」和「exited」分开说。
    last: ContainerStatus | None = None
    attempts: int = 0
    elapsed_s: float = 0.0
    messages: list[str] = field(default_factory=list)


def wait_until_healthy(
    compose: Path,
    service: str = POSTGRES_SERVICE,
    *,
    timeout: float = HEALTH_TIMEOUT_S,
    interval: float = HEALTH_POLL_INTERVAL_S,
    runner: Runner | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    on_progress: Callable[[ContainerStatus], None] | None = None,
) -> WaitReport:
    """轮询到容器可接受连接，或超时。

    **为什么不用 `docker compose up -d --wait`**：`--wait` 在不同 compose
    版本上的行为不一致（有些版本 `--wait` 超时后退出码仍是 0），而这正是
    「起没起来」这件事唯一要判对的地方。自己轮询 `docker inspect` 的输出
    是同一个信息来源，但语义由我们定义。

    `sleep` / `clock` 可注入：否则测超时路径得真的睡 90 秒。
    """
    started_at = clock()
    report = WaitReport(ok=False)
    last_status: ContainerStatus | None = None
    while True:
        elapsed = clock() - started_at
        report.elapsed_s = elapsed
        report.attempts += 1

        cid = container_id(compose, service, runner=runner)
        if cid is None:
            # 容器在轮询过程中消失了（有人在另一个终端 `compose down`）：
            # 不是超时，直接失败并说清楚。
            report.messages.append(f"{service} 容器不存在（可能被其他终端停掉了）")
            return report

        status = container_status(cid, runner=runner)
        if status is None:
            report.messages.append(f"读不到 {service} 容器的状态")
            return report
        last_status = status
        report.last = status
        if on_progress is not None:
            on_progress(status)

        if status.ready:
            report.ok = True
            return report

        # 死了就没什么可等的 —— 继续轮询只会让用户白等 90 秒。
        if status.status in ("exited", "dead"):
            report.messages.append(
                f"{service} 容器已退出（state={status.status}）。查看日志："
                f"docker compose -f {compose} logs --tail 30 {service}"
            )
            return report

        if elapsed >= timeout:
            break

        sleep(interval)

    report.messages.append(
        f"等待 {service} 就绪超过 {timeout:.0f} 秒，最后状态："
        f"{last_status.status}/{last_status.health}。"
        "常见原因：Docker Desktop 冷启动慢（再等一会儿）、磁盘满、"
        f"5432 端口被别的程序占用。诊断：docker compose -f {compose} logs --tail 30 {service}"
    )
    return report


__all__ = [
    "COMPOSE_UP_TIMEOUT_S",
    "DAEMON_PROBE_TIMEOUT_S",
    "DockerError",
    "HEALTH_POLL_INTERVAL_S",
    "HEALTH_TIMEOUT_S",
    "POSTGRES_SERVICE",
    "CommandResult",
    "ContainerStatus",
    "Runner",
    "WaitReport",
    "compose_ps",
    "compose_stop",
    "compose_up",
    "container_id",
    "container_status",
    "daemon_running",
    "docker_cli",
    "wait_until_healthy",
]

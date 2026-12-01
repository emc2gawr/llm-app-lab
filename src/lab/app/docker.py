"""Docker / Compose 编排：把「数据库该在跑」变成可调用的函数，只报错不决定退出码。

用 CLI 不用 docker SDK（Windows + Desktop + WSL 下 SDK 易出怪问题）；每次命令与 `wait_until_healthy` 各一层超时。"""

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

#: `docker info` 的上限：超时说明 Desktop 卡住（实测本机 0.7 秒）。
DAEMON_PROBE_TIMEOUT_S = 5.0

#: `compose up -d` 的上限；冷启动拉镜像时才会花掉这么久。
COMPOSE_UP_TIMEOUT_S = 120.0

#: 等 healthy 的总上限（Docker Desktop 冷启动 30–60 秒 + 容器初始化）。
HEALTH_TIMEOUT_S = 90.0

#: 轮询间隔：1 秒足够（healthcheck 本身是 5 秒一次）。
HEALTH_POLL_INTERVAL_S = 1.0


class DockerError(RuntimeError):
    """docker 调用失败。`str(exc)` 一定是**能直接打给用户看**的一句话。"""


@dataclass(frozen=True)
class CommandResult:
    """一次外部命令的结果；`returncode is None` 表示**超时**（进程被杀，没有退出码）。"""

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
    """跑命令；`errors="replace"` 必需 —— Windows 上 docker.exe 会输出本地代码页，text=True 会抛 UnicodeDecodeError。"""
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
        # FileNotFoundError/PermissionError：CLI 存在性由 docker_cli() 提前判，到这里是别的 I/O 问题。
        raise DockerError(f"执行 {argv[0]} 失败：{exc}") from exc
    return CommandResult(
        args=argv,
        returncode=proc.returncode,
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
    )


def _run(args: Sequence[str], timeout: float, runner: Runner | None) -> CommandResult:
    return (runner or _subprocess_runner)(args, timeout)


def docker_cli() -> str | None:
    """docker CLI 的绝对路径；没装返回 `None`（用 which 解析，比裸 `docker` 可控）。"""
    return shutil.which("docker")


def daemon_running(
    *, timeout: float = DAEMON_PROBE_TIMEOUT_S, runner: Runner | None = None
) -> bool:
    """`docker info` 在超时内成功即为真：`docker --version` 不连 daemon，Desktop 没开会误判。"""
    cli = docker_cli()
    if cli is None:
        return False
    result = _run([cli, "info", "--format", "{{.ServerVersion}}"], timeout, runner)
    return result.ok


@dataclass(frozen=True)
class ContainerStatus:
    """`docker inspect` 里我们关心的两个字段。"""

    #: created / running / paused / restarting / exited / dead
    status: str
    #: healthy / unhealthy / starting / none（没有 healthcheck 时是 none）
    health: str

    @property
    def ready(self) -> bool:
        """跑着且（健康或没有 healthcheck）才算可用；`starting` 不算 —— 那时连上去会报 database system is starting up。"""
        if self.status != "running":
            return False
        return self.health in ("healthy", "none")


#: `docker inspect` 输出模板：用 `|` 分隔两字段，比 --format json 好解析。
_INSPECT_FORMAT = (
    "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}"
)


def container_id(
    compose: Path, service: str = POSTGRES_SERVICE, *, runner: Runner | None = None
) -> str | None:
    """compose 项目里某服务的容器 ID；不存在返回 `None`（`ps -q --all` 能区分「停着」与「没建过」）。"""
    cli = docker_cli()
    if cli is None:
        raise DockerError("未检测到 docker 命令。")
    result = _run(
        [cli, "compose", "-f", str(compose), "ps", "-q", "--all", service],
        DAEMON_PROBE_TIMEOUT_S,
        runner,
    )
    if not result.ok:
        # `ps` 失败通常意味着 compose 文件读不了或 service 名写错，不是「没有容器」。
        raise DockerError(f"读取 {service} 容器状态失败：{result.output() or '（无输出）'}")
    # 输出可能有多行（理论上 service 只有一个副本，但 `--scale` 时不是）。
    first = result.stdout.strip().splitlines()
    return first[0].strip() if first and first[0].strip() else None


def container_status(container: str, *, runner: Runner | None = None) -> ContainerStatus | None:
    """读容器状态，不存在返回 `None`；刻意不抛异常 —— `inspect` 对「不存在」和「docker 挂了」都失败。"""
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
    """`docker compose up -d <service>` 只起一个服务；不带服务名会把 app 也拉起来。"""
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
    """`docker compose stop <service>`：用 stop 不用 down —— down 删容器和网络，数据在命名卷里不丢。"""
    cli = docker_cli()
    if cli is None:
        return
    _run([cli, "compose", "-f", str(compose), "stop", service], COMPOSE_UP_TIMEOUT_S, runner)


def compose_ps(compose: Path, *, runner: Runner | None = None) -> list[dict[str, Any]]:
    """`docker compose ps --format json`；输出可能是一行一个 JSON 或一个数组，两种都接。"""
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
    """轮询到容器可接受连接或超时；不用 `compose up -d --wait`（各版本超时退出码不一致）。"""
    started_at = clock()
    report = WaitReport(ok=False)
    last_status: ContainerStatus | None = None
    while True:
        elapsed = clock() - started_at
        report.elapsed_s = elapsed
        report.attempts += 1

        cid = container_id(compose, service, runner=runner)
        if cid is None:
            # 容器在轮询中消失了（有人在另一个终端 compose down）：不是超时，直接失败。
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

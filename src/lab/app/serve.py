"""W8-A3：`lab serve` —— 一条命令把整个应用跑起来。

这个模块有六个职责，顺序不能变（后面每个都依赖前一个成功）：

    1. 数据目录存在？          -> 不存在就提示 lab init，不偷偷建
    2. 前端产物存在？          -> 不存在就报清楚该装什么
    3. 数据库就绪？            -> A4：按需拉起 compose、等 healthy（--no-db 跳过）
    4. 迁移到 head？           -> 不然表不存在，第一个请求就 500
    5. 端口可用？              -> 被占就往上找，并打印真实 URL
    6. 起 uvicorn + 轮询 healthz -> 就绪再开浏览器

**为什么 1/2 直接失败而不是降级**：
数据目录不存在就往下走，会在第一次 `save_upload()` 时抛 `FileNotFoundError`；
前端产物缺失就往下走，`/app/` 会 404 而 `/` 正常 —— 用户会以为「前端没做」。
两者都是**在错误的时刻以错误的形式**暴露，不如在启动时用一句话说清。

**为什么 5 要自动换端口**：`lab serve` 起两次是最常见的手误；直接报
`OSError: [Errno 98] Address already in use` 会让用户以为程序坏了。
往上找一个空闲端口并打印真实 URL，用户点一下就能用。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import socket
import sys
import webbrowser
from dataclasses import dataclass
from pathlib import Path

from lab import paths
from lab.app import docker as docker_mod
from lab.app import migrations as migrations_mod
from lab.app import output as out
from lab.providers.store import load_all as load_providers

#: 端口从 `--port` 开始往上试多少个。20 个足够（用户不会有 20 个实例）。
PORT_SCAN_LIMIT = 20

#: 会改变 uvicorn worker 数的环境变量名。**必须钉成 1**，见下面
#: `_forced_single_worker` 的长注释。
WORKER_ENV_VARS: tuple[str, ...] = ("WEB_CONCURRENCY", "UVICORN_WORKERS")

#: 等 `/healthz` 返回 200 的上限。uvicorn 本身启动是毫秒级，
#: 慢的是 app 构造（加载 providers、挂中间件），5 秒覆盖得住。
HEALTH_CHECK_TIMEOUT_S = 30.0

#: `/healthz` 的轮询间隔。
HEALTH_POLL_INTERVAL_S = 0.1


def requested_worker_count() -> int:
    """环境变量里要求的 worker 数（没设或读不成整数就是 1）。

    单独抽成函数是为了让 `lab doctor` 和 `lab serve` 用**同一套判据**：
    两边各写一份解析逻辑，迟早会有一条把 `WEB_CONCURRENCY=" 4 "`（带空格）
    当成 1、另一条当成 4。
    """
    for name in WORKER_ENV_VARS:
        raw = os.environ.get(name)
        if raw is None or not raw.strip():
            continue
        try:
            value = int(raw.strip())
        except ValueError:
            # 不是数字就当没设。uvicorn 自己遇到这种情况会直接崩在
            # `int(os.environ[...])` 上，比我们更不友好，但那是它的行为。
            continue
        if value > 1:
            return value
    return 1


@dataclass
class ServeContext:
    """一次 `lab serve` 期间需要跨阶段传递的状态。

    `started_db` 决定退出时要不要停容器：**只有本次拉起的才停**。
    如果容器本来就在跑（另一个终端连着它），停掉会打断别人的工作。
    """

    app_data_dir: Path
    web_dir: Path
    host: str
    port: int
    started_db: bool = False

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"


# ---------------------------------------------------------------- 前置检查


def _check_data_dir(data_dir: Path) -> str | None:
    """数据目录存在吗。返回错误信息（None 表示通过）。"""
    if data_dir.is_dir():
        return None
    return (
        f"数据目录不存在：{data_dir}\n"
        "  第一次运行请先执行：lab init\n"
        "  （不想用默认位置就 lab init --data-dir <路径>，或设 LAB_DATA_DIR）"
    )


def _check_web_assets(web_dir: Path) -> str | None:
    """前端产物在吗。**只看 index.html**：目录存在但构建中断时是空的。"""
    if (web_dir / "index.html").is_file():
        return None
    return (
        f"前端产物缺失：{web_dir / 'index.html'} 不存在\n"
        "  装的是 wheel 的话，用 release 包里的完整版本（开发版 wheel 可能没打包前端）；\n"
        "  从源码跑的话，先构建前端：bash scripts/build_wheel.sh --skip-web 之前先\n"
        "  cd web && pnpm install && VITE_BASE=/app/ pnpm build"
    )


# ---------------------------------------------------------------- 端口


def find_free_port(host: str, start: int, *, limit: int = PORT_SCAN_LIMIT) -> int | None:
    """从 `start` 往上找第一个能 bind 的端口。

    **直接尝试 bind 而不是先 `connect` 探测**：探测和真正绑定之间有竞态
    （探测完到 uvicorn 绑定之间，别的进程可能占掉），而 bind 成功本身就
    证明了可用 —— 只是要马上 close 让位给 uvicorn。
    `SO_REUSEADDR` 不开：开了以后 TIME_WAIT 状态的端口也会「可用」，
    而 uvicorn 去绑定同样会失败（它不设这个选项）。

    返回 `None` 表示 `limit` 个都没空。
    """
    for offset in range(limit):
        candidate = start + offset
        if candidate > 65535:
            break
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, candidate))
            except OSError:
                continue
        return candidate
    return None


def port_is_free(host: str, port: int) -> bool:
    """单点检查（`lab doctor` 用）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


# ---------------------------------------------------------------- 数据库


def _prepare_database(compose: Path) -> tuple[bool, str | None]:
    """确保 postgres 容器在跑且 healthy。

    返回 `(本次是否由我们拉起, 错误信息)`。

    四种情况对应四种提示，**不能合并成一句「数据库不可用」**：
    没装 docker / 装了但没开 / 容器不健康 / 等超时 —— 用户要做的事完全不同。
    """
    if docker_mod.docker_cli() is None:
        return False, (
            "未检测到 Docker。本项目需要 Docker 跑数据库。\n"
            "  安装：https://docs.docker.com/get-docker/\n"
            "  或者用 lab serve --no-db 以纯聊天模式启动（知识库与检索不可用）"
        )

    if not docker_mod.daemon_running():
        return False, (
            "Docker 已安装但守护进程未运行。\n"
            "  Windows / macOS：打开 Docker Desktop 并等状态栏变绿\n"
            "  Linux：sudo systemctl start docker\n"
            "  或者用 lab serve --no-db 以纯聊天模式启动"
        )

    try:
        existing_id = docker_mod.container_id(compose)
    except docker_mod.DockerError as exc:
        return False, str(exc)

    started_db = False
    if existing_id is None:
        out.info("数据库容器不存在，正在创建（第一次运行要下载镜像，可能慢）…")
        try:
            docker_mod.compose_up(compose)
        except docker_mod.DockerError as exc:
            return False, str(exc)
        started_db = True
    else:
        # 容器存在：可能在跑（等它 healthy 就行），也可能是上次 stop 的（要 up）。
        status = docker_mod.container_status(existing_id)
        if status is not None and status.ready:
            out.info("数据库已在运行")
            return False, None
        out.info("数据库容器存在但未就绪，正在启动…")
        try:
            docker_mod.compose_up(compose)
        except docker_mod.DockerError as exc:
            return False, str(exc)
        started_db = True

    out.info("等待数据库就绪（首次初始化约 10–20 秒）…")
    report = docker_mod.wait_until_healthy(compose)
    if not report.ok:
        return started_db, "\n".join(report.messages) or "数据库没能就绪"
    out.ok("数据库已就绪")
    return started_db, None


def _run_migrations(migrations: Path) -> str | None:
    """把库升到 head。返回错误信息（None 表示通过）。"""
    out.info("检查数据库迁移…")
    result = migrations_mod.upgrade_to_head(migrations=migrations)
    if not result.ok:
        return (
            f"数据库迁移失败：{result.message}\n"
            f"  手动重试：alembic -c <仓库>/alembic.ini upgrade head\n"
            f"  迁移脚本目录：{migrations}"
        )
    if result.already_current:
        out.ok(f"数据库已是最新（{result.head}）")
    else:
        out.ok(f"数据库已迁移到 {result.head}")
    return None


# ---------------------------------------------------------------- 起服务


def _build_uvicorn_config(ctx: ServeContext, *, log_level: str, reload: bool) -> object:
    """构造 uvicorn.Config。

    **reload 与非 reload 走两条不同的路**，不是配置差异：

    - `reload=False`：传 `create_app()` 的**实例**。这样 lifespan、中间件、
      路由都在当前进程里建好，出错能立刻看到堆栈。
    - `reload=True`：必须传 `"lab.api.main:app"` 这个**字符串**。uvicorn 的
      reloader 靠 `subprocess` 重启子进程、由子进程自己 import 这个字符串；
      传对象时它会警告 "You must pass the application as an import string to
      enable reload"。所以 reload 模式下走模块末尾那个默认的 `app` 实例，
      参数（cors_origins / log_json）拿不到 —— 开发时用默认值足够。

    **两条路都显式传 `workers=1`**：不传的话 `uvicorn.Config.load()` 会读
    `WEB_CONCURRENCY`（`uvicorn/config.py:358`）把它变成 N，而多 worker 会让
    写操作审批**永远超时** —— `ApprovalBroker` 的待审表是进程内的
    `dict[str, asyncio.Future]`，SSE 那条协程和答复那条 HTTP 连接一旦落在
    不同进程就互相看不见，120 秒后按 `cancelled` 结束。显式传 `workers=1`
    时 `load()` 里那句 `if workers is None` 不成立，环境变量被彻底忽略
    （实测：`WEB_CONCURRENCY=4` + 显式 `workers=1` → `cfg.workers == 1`）。
    """
    import uvicorn

    if reload:
        config = uvicorn.Config(
            "lab.api.main:app",
            host=ctx.host,
            port=ctx.port,
            log_level=log_level.lower(),
            reload=True,
            # 见 docstring：不钉住就会被 WEB_CONCURRENCY 改写。
            workers=1,
            # reload_dirs 必须给，否则 uvicorn 会监听整个 cwd；
            # 从用户目录启动时那等于监听整个 home，慢到不可用。
            reload_dirs=[str(src_dir)] if (src_dir := _src_dir()) else None,
        )
        return config

    from lab.api.main import create_app

    return uvicorn.Config(
        create_app(),
        host=ctx.host,
        port=ctx.port,
        log_level=log_level.lower(),
        # 见 docstring：不钉住就会被 WEB_CONCURRENCY 改写。
        workers=1,
    )


def _src_dir() -> Path | None:
    """仓库的 `src/` 目录（reload 监听范围）；安装版没有，返回 None。"""
    root = paths.repo_root()
    return None if root is None else root / "src"


async def _serve_async(ctx: ServeContext, *, log_level: str, reload: bool) -> None:
    """跑 uvicorn，直到收到 SIGINT/SIGTERM。

    **为什么用 `uvicorn.Server` + `await serve()` 而不是 `uvicorn.run()`**：
    `uvicorn.run()` 会自己 `asyncio.run()`，于是我们没有地方插入
    「等服务就绪再开浏览器」这一步 —— 它是个阻塞调用，返回时服务已经在关了。
    自己持有 `Server` 对象才能 `await` 一个「等 started 变 True」的循环。

    **信号处理交给 uvicorn**：`Server.serve()` 内部 `with self.capture_signals()`
    已经装了 SIGINT/SIGTERM 处理器（见 uvicorn/server.py），并且会恢复原来的。
    我们再装一层只会互相覆盖 —— 这正是「Ctrl+C 之后残留进程」的经典成因。
    """
    import uvicorn

    server = uvicorn.Server(_build_uvicorn_config(ctx, log_level=log_level, reload=reload))  # type: ignore[arg-type]
    out.ok(f"服务启动中：{ctx.url}")
    out.info(f"Web UI：{ctx.url}/app/", level=2)
    # 环境变量被忽略这件事必须**说出来**：用户设了 WEB_CONCURRENCY=4 却看到
    # 只有一个进程，会怀疑自己设错了地方；而如果他因此换去 `uvicorn --workers 4`
    # 直接跑，审批就会静默超时 —— 那才是真正难查的那一半。
    requested_workers = requested_worker_count()
    if requested_workers > 1:
        out.warn(f"检测到 {WORKER_ENV_VARS[0]}={requested_workers}，但 lab serve 固定单 worker")
        out.info(
            "写操作审批的待审表是进程内的，多 worker 时答复会和等待中的请求落在"
            "不同进程，审批会等到超时才结束。这个变量在 lab serve 下不生效。",
            level=2,
        )

    serve_task = asyncio.create_task(server.serve())
    try:
        await _wait_started(server, serve_task)
        await serve_task
    finally:
        # 兜底：如果 `_wait_started` 抛了（比如端口在 bind 那一刻被抢），
        # serve_task 会成为孤儿 —— 它自己不会退出，进程会被它挂着。
        if not serve_task.done():
            server.should_exit = True
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(serve_task, timeout=5.0)


async def _wait_started(server: object, serve_task: asyncio.Task[None]) -> None:
    """等 uvicorn 真正开始监听。

    判据是 `server.started`（uvicorn 在 bind + 注册完路由之后置 True），
    而不是「sleep 若干秒」：机器快慢差很多，sleep 要么白等要么不够。
    同时盯 `serve_task`：bind 失败时 uvicorn 会**直接返回**（不抛异常，
    只打一行 `[Errno 98]` 的日志），只看 `started` 会永远等下去。
    """
    deadline = asyncio.get_running_loop().time() + HEALTH_CHECK_TIMEOUT_S
    while True:
        if getattr(server, "started", False):
            return
        if serve_task.done():
            # uvicorn 已经退出了 —— 把它的异常（若有）原样抛出去。
            serve_task.result()
            return
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError(f"服务在 {HEALTH_CHECK_TIMEOUT_S:.0f} 秒内没有启动完成")
        await asyncio.sleep(HEALTH_POLL_INTERVAL_S)


def _open_browser_when_ready(url: str) -> None:
    """后台线程轮询 `/healthz`，200 之后打开浏览器。

    **不 shuffle**：uvicorn 的 `started` 只代表「开始监听」，第一个请求
    仍可能撞上 app 初始化。真打一次 `/healthz` 才算「能用」。

    用线程而不是协程：`webbrowser.open()` 是阻塞的（它会等浏览器进程
    响应 D-Bus / shell），在事件循环里调用会卡住所有请求。
    """
    import threading
    import time
    import urllib.error
    import urllib.request

    def _worker() -> None:
        deadline = time.monotonic() + HEALTH_CHECK_TIMEOUT_S
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{url}/healthz", timeout=1.0) as resp:  # noqa: S310
                    if resp.status == 200:
                        webbrowser.open(url)
                        return
            except (urllib.error.URLError, OSError, ValueError):
                # 服务还没接上，重试。`ValueError` 兜住 urlopen 对非法 URL 的报错。
                pass
            time.sleep(HEALTH_POLL_INTERVAL_S)

    threading.Thread(target=_worker, name="lab-open-browser", daemon=True).start()


# ---------------------------------------------------------------- 入口


def run_serve(args: argparse.Namespace) -> int:
    host: str = str(getattr(args, "host", "127.0.0.1"))
    requested_port: int = int(getattr(args, "port", 8000))
    no_browser: bool = bool(getattr(args, "no_browser", False))
    no_db: bool = bool(getattr(args, "no_db", False))
    reload: bool = bool(getattr(args, "reload", False))

    data_dir = paths.app_data_dir()
    web_dir = paths.web_assets_dir()

    # ------------------------------------------------------------ 前置检查
    # `.env` 不再参与启动判定（W12）：模型不从这里读了，缺文件也能起来。
    problems = [
        msg for msg in (_check_data_dir(data_dir), _check_web_assets(web_dir)) if msg is not None
    ]
    if problems:
        for msg in problems:
            out.error(msg)
        return 1

    out.head("启动 LLM App Lab")
    out.info(f"数据目录：{data_dir}")
    env_path = paths.env_file()
    env_line = str(env_path) if env_path.is_file() else f"{env_path}（未创建，使用默认配置）"
    out.info(f"配置文件：{env_line}")
    out.info(f"前端产物：{web_dir}")

    # 模型来自设置页写的 `data/providers.json`，不是 `.env`。启动时把「配了几个」
    # 说出来：没有模型时应用照样能起来，但对话 / Agent 会 409 —— 提前一句话，
    # 省掉用户一次「为什么一发消息就报错」的排查。
    providers = load_providers()
    model_count = sum(len(config.models) for config in providers)
    if model_count:
        out.info(f"模型：{model_count} 个（来自 {len(providers)} 个 provider）")
    else:
        out.warn("还没配置任何模型：打开 Web 界面 → 设置 → 模型提供商，添加一个 API")

    compose = paths.compose_file()
    migrations_dir = paths.migrations_dir()

    # ------------------------------------------------------------ 数据库
    started_db = False
    if no_db:
        out.warn("--no-db：跳过数据库，知识库 / 检索 / 问答将不可用")
    else:
        if not compose.is_file():
            out.error(
                f"找不到 compose.yaml：{compose}\n"
                "  装的是 wheel 的话请用完整 release 包；从源码跑请确认仓库根有 compose.yaml"
            )
            return 1
        started_db, db_error = _prepare_database(compose)
        if db_error is not None:
            out.error(db_error)
            if started_db:
                # 我们拉起来的容器停在半路，留着会让下次启动困惑（它不是健康态）。
                _stop_container_quietly(compose)
            return 1

        # 迁移必须在数据库就绪之后、起 uvicorn 之前：run_migrations_online()
        # 内部会 asyncio.run()，进了 uvicorn 的事件循环就叫不动了。
        migration_error = _run_migrations(migrations_dir)
        if migration_error is not None:
            out.error(migration_error)
            if started_db:
                _stop_container_quietly(compose)
            return 1

    # ------------------------------------------------------------ 端口
    port = find_free_port(host, requested_port)
    if port is None:
        out.error(
            f"端口 {requested_port}–{requested_port + PORT_SCAN_LIMIT - 1} 都被占用了。\n"
            "  换一个范围：lab serve --port 18000"
        )
        if started_db:
            _stop_container_quietly(compose)
        return 1
    if port != requested_port:
        out.warn(f"端口 {requested_port} 被占用，改用 {port}")

    ctx = ServeContext(
        app_data_dir=data_dir,
        web_dir=web_dir,
        host=host,
        port=port,
        started_db=started_db,
    )

    if not no_browser:
        _open_browser_when_ready(ctx.url)

    # ------------------------------------------------------------ 跑
    try:
        asyncio.run(_serve_async(ctx, log_level="info", reload=reload))
    except KeyboardInterrupt:
        # uvicorn 自己装了信号处理器，正常情况下不会走到这里；
        # 但 `asyncio.run()` 在 Windows 上对 SIGINT 的处理有个已知差异，
        # 兜住它至少能保证下面 finally 的清理和「退出码 0」。
        pass
    except TimeoutError as exc:
        out.error(str(exc))
        return 1
    finally:
        out.head("正在退出")
        if started_db:
            # 只在本次拉起时停容器。容器是别人的就留着 —— 停掉会打断
            # 另一个终端里正在跑的会话。
            out.info("停止本次启动的数据库容器…")
            _stop_container_quietly(compose)
        else:
            out.info("数据库容器保持运行（不是本次启动的）")
        out.info("已退出")

    return 0


def _stop_container_quietly(compose: Path) -> None:
    """停容器，失败只警告。

    退出路径上不能因为清理失败而改变退出码：用户按 Ctrl+C 是想退出，
    不是想看一个容器停止失败的错误。
    """
    try:
        docker_mod.compose_stop(compose)
    except docker_mod.DockerError as exc:
        out.warn(f"停止数据库容器失败（不影响数据）：{exc}")


__all__ = [
    "HEALTH_CHECK_TIMEOUT_S",
    "PORT_SCAN_LIMIT",
    "ServeContext",
    "find_free_port",
    "port_is_free",
    "run_serve",
]


if __name__ == "__main__":  # pragma: no cover
    sys.exit(run_serve(argparse.Namespace()))

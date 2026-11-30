"""W8-A3：`lab doctor` —— 把「为什么跑不起来」从「用户猜」变成「程序说」。

这是本阶段最能提升「应用感」的一个命令，也是和「一堆脚本」的核心区别：
脚本失败时给的是堆栈，它给的是「哪一项不满足 + 该怎么修」。

**设计上三条规矩**：

1. **永远跑完，不在第一条失败处停**。用户想知道的是「一共有几个问题」，
   而不是修一个、再跑一次、发现还有第二个。
2. **每条失败都带一个可执行的下一步**。只说「数据库连不上」等于没说 ——
   得说清是「Docker 没开」还是「DATABASE_URL 写错了」。
3. **检查本身不许崩**。这里调用的每个探测都可能抛异常（网络、子进程、
   文件权限），任何一个抛出来都会让整份报告断在中间 —— 而报告的价值恰恰
   在于「完整」。所以每条检查外面都有兜底。

退出码：全部通过 0，有问题 1。这样脚本里能 `lab doctor && lab serve`。
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lab import paths
from lab.app import docker as docker_mod
from lab.app import migrations as migrations_mod
from lab.app import output as out
from lab.providers.store import load_all as load_providers
from lab.providers.store import providers_path


@dataclass
class CheckResult:
    """一条检查的结果。

    `fix` 是**给人看的下一步**（多行字符串），不是异常 —— doctor 的产出是
    建议，不是错误。
    """

    name: str
    passed: bool
    detail: str = ""
    fix: str = ""
    #: 这条不通过是否代表「跑不起来」（False 表示只是某项功能不可用）。
    blocking: bool = True


@dataclass
class Report:
    results: list[CheckResult] = field(default_factory=list)

    @property
    def failed(self) -> list[CheckResult]:
        return [r for r in self.results if not r.passed]

    @property
    def blocking_failures(self) -> list[CheckResult]:
        return [r for r in self.failed if r.blocking]

    @property
    def ok(self) -> bool:
        """只要没有**阻断性**失败就算可用。

        非阻断项（比如「数据库没起」在 `--no-db` 模式下）不改变退出码：
        否则用户每次纯聊天模式都要看到 doctor 报失败。
        """
        return not self.blocking_failures


def _safe(name: str, probe: Callable[[], CheckResult]) -> CheckResult:
    """跑一条检查；探针自己抛异常也要变成一条失败结果。

    没有这层，一个 `PermissionError` 就会让 doctor 停在半路，而用户看到的
    是「程序崩了」而不是「这一项没通过」—— 前者会让他去查 bug，后者他会去修环境。
    """
    try:
        return probe()
    except Exception as exc:  # noqa: BLE001 - doctor 的职责就是兜住一切
        return CheckResult(
            name=name,
            passed=False,
            detail=f"检查时出错：{type(exc).__name__}: {exc}",
            fix="这是程序自身的问题，请把上面这行连同 lab --version 一起反馈",
        )


# ---------------------------------------------------------------- 各条检查


def _check_data_dir() -> CheckResult:
    data_dir = paths.app_data_dir()
    if data_dir.is_dir():
        return CheckResult("数据目录", True, detail=str(data_dir))
    return CheckResult(
        "数据目录",
        False,
        detail=f"不存在：{data_dir}",
        fix="执行 lab init（或 lab init --data-dir <路径> 换个位置）",
    )


def _check_env_file() -> CheckResult:
    """`.env` 是可选的（W12）：模型不再从这里读，缺文件也能起来。

    这条检查保留下来的唯一目的是**发现老版本残留的 `LLM_*`**。那些字段已经从
    `Settings` 里删掉了，pydantic 的 `extra="ignore"` 会静默忽略它们 ——
    用户很容易以为「我在 .env 里填的 key 还在生效」，然后困惑为什么模型不可用。
    与其沉默，不如在体检时主动说一句「已不再生效」。
    """
    env_path = paths.env_file()
    if not env_path.is_file():
        return CheckResult("配置文件", True, detail=f"未创建（使用默认配置）：{env_path}")
    legacy = _read_env_value(env_path, "LLM_API_KEY")
    if legacy is not None:
        return CheckResult(
            "配置文件",
            True,
            detail=f"{env_path}（里面有 LLM_* 旧配置，已不再生效）",
            fix="模型与密钥改到 Web 设置页的「模型提供商」里配置；.env 里的 LLM_* 可以删掉",
        )
    return CheckResult("配置文件", True, detail=str(env_path))


def _read_env_value(env_path: Path, name: str) -> str | None:
    """从 `.env` 里读某个键的值；键不存在返回 None。

    自己解析而不是用 `dotenv_values`：要区分「键不存在」和「键存在但值为空」，
    而 `dotenv_values` 两者都给空字符串。
    """
    try:
        text = env_path.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        if key.strip() == name:
            return value.strip().strip("\"'")
    return None


def _check_web_assets() -> CheckResult:
    web_dir = paths.web_assets_dir()
    index = web_dir / "index.html"
    if index.is_file():
        return CheckResult("前端产物", True, detail=str(web_dir))
    return CheckResult(
        "前端产物",
        False,
        detail=f"缺少 {index}",
        fix=(
            "装的是 wheel：换 release 包里的完整版本（/app/ 会 404 但 / 仍可用）\n"
            "从源码跑：cd web && pnpm install && VITE_BASE=/app/ pnpm build"
        ),
    )


def _check_docker_cli() -> CheckResult:
    cli = docker_mod.docker_cli()
    if cli is not None:
        return CheckResult("Docker 安装", True, detail=cli)
    return CheckResult(
        "Docker 安装",
        False,
        detail="未检测到 docker 命令",
        fix=(
            "安装 Docker：https://docs.docker.com/get-docker/\n"
            "不想装：lab serve --no-db 以纯聊天模式运行（知识库/检索/问答不可用）"
        ),
    )


def _check_docker_daemon() -> CheckResult:
    if docker_mod.docker_cli() is None:
        # CLI 都没有，daemon 检查没有意义 —— 标成通过但说明跳过，
        # 否则同一条根因会报两次失败，用户会以为有两个问题。
        return CheckResult("Docker 守护进程", True, detail="跳过（没有 docker 命令）")
    if docker_mod.daemon_running():
        return CheckResult("Docker 守护进程", True, detail="响应正常")
    return CheckResult(
        "Docker 守护进程",
        False,
        detail="已安装但未运行",
        fix=(
            "Windows / macOS：打开 Docker Desktop，等状态栏图标变绿\n"
            "Linux：sudo systemctl start docker\n"
            "或用 lab serve --no-db 跳过数据库"
        ),
    )


def _check_postgres_container() -> CheckResult:
    if docker_mod.docker_cli() is None or not docker_mod.daemon_running():
        return CheckResult("数据库容器", True, detail="跳过（Docker 不可用）")
    compose = paths.compose_file()
    if not compose.is_file():
        return CheckResult(
            "数据库容器",
            False,
            detail=f"找不到 {compose}",
            fix="用 release 包里的完整版本（compose.yaml 随包分发）",
        )

    cid = docker_mod.container_id(compose)
    if cid is None:
        return CheckResult(
            "数据库容器",
            False,
            detail="容器不存在",
            fix="跑 lab serve，它会自动创建并等待就绪",
        )
    status = docker_mod.container_status(cid)
    if status is None:
        return CheckResult(
            "数据库容器",
            False,
            detail="容器存在但读不到状态",
            fix=f"docker compose -f {compose} ps 查看，必要时 docker compose -f {compose} up -d postgres",
        )
    if status.ready:
        return CheckResult("数据库容器", True, detail=f"{status.status}/{status.health}")
    return CheckResult(
        "数据库容器",
        False,
        detail=f"{status.status}/{status.health}",
        fix=(
            "跑 lab serve，它会自动拉起并等到就绪\n"
            f"仍不行就看日志：docker compose -f {compose} logs --tail 30 postgres"
        ),
    )


def _check_database_connection() -> CheckResult:
    compose = paths.compose_file()
    if not compose.is_file():
        return CheckResult("数据库连接", True, detail="跳过（没有 compose.yaml）")
    # 和 `_check_postgres_container` 用同一道门：Docker 不可用时连
    # `docker compose ps` 都会失败，`container_id()` 会抛 DockerError，
    # 于是这一条会报成「检查时出错…这是程序自身的问题」—— 明明是上一行
    # 已经说清楚的根因，却被算成第二个阻断项，用户会以为有两个毛病要修。
    if docker_mod.docker_cli() is None or not docker_mod.daemon_running():
        return CheckResult("数据库连接", True, detail="跳过（Docker 不可用）")
    cid = docker_mod.container_id(compose)
    if cid is None:
        return CheckResult("数据库连接", True, detail="跳过（容器未创建）")

    state = migrations_mod.check_state(paths.migrations_dir())
    if state.reachable:
        return CheckResult("数据库连接", True, detail="SELECT 1 成功")
    return CheckResult(
        "数据库连接",
        False,
        detail=state.message,
        fix=(
            "数据库容器起来了但连不上，多半是 DATABASE_URL 不对\n"
            "  默认值应为 postgresql+psycopg://llm:llm_dev_pw@127.0.0.1:5432/llm\n"
            "  端口映射被改过的话要跟着改 .env"
        ),
    )


def _check_migrations() -> CheckResult:
    migrations_dir = paths.migrations_dir()
    head = migrations_mod.head_revision(migrations_dir)
    if head is None:
        return CheckResult(
            "迁移版本",
            False,
            detail=f"读不到迁移脚本：{migrations_dir}",
            fix="确认 alembic/ 目录（或安装版的 lab/deploy/migrations）完整",
        )

    state = migrations_mod.check_state(migrations_dir)
    if not state.reachable:
        return CheckResult("迁移版本", True, detail="跳过（数据库连不上）")
    if state.current is None:
        return CheckResult(
            "迁移版本",
            False,
            detail=f"库里没有任何迁移记录（head={head}）",
            fix="lab serve 会自动迁移，或 lab init 重试一次",
        )
    if state.current != head:
        return CheckResult(
            "迁移版本",
            False,
            detail=f"当前 {state.current}，最新 {head}",
            fix="lab serve 会自动升级，或 lab init 重试一次",
        )
    return CheckResult("迁移版本", True, detail=f"已是最新（{head}）")


def _check_models() -> CheckResult:
    """模型来源：设置页写的 `data/providers.json`。

    为什么不再探上游：现在**一个 provider 都没配**是正常的初始状态，不该被报成
    错误；而且每家的地址、密钥都不同，逐个探测会把 doctor 变成一个慢命令
    （每家一次公网请求）。连通性交给设置页每张卡片上的「测试」按钮
    （`POST /admin/providers/{id}/models:discover`）—— 它知道该用哪家的地址和
    密钥，失败时也能说清是 401 还是连不上。
    """
    providers = load_providers()
    total = sum(len(config.models) for config in providers)
    if total == 0:
        return CheckResult(
            "模型来源",
            False,
            detail=f"还没有配置任何模型（{providers_path()}）",
            fix=(
                "打开 Web 界面 → 设置 → 模型提供商 → 添加一个 API（地址 + 密钥）；"
                "或直接写 data/providers.json"
            ),
        )
    first = providers[0]
    default = f"{first.id}/{first.models[0]}" if first.models else f"{first.id}（没有模型）"
    return CheckResult(
        "模型来源",
        True,
        detail=f"{len(providers)} 个 provider / {total} 个模型，默认 {default}",
    )


def _check_mcp_servers() -> CheckResult:
    """逐台连一遍用户配的 MCP 服务器。

    为什么要真连：配置文件合法不代表服务器能起来。npx 包名打错、node 版本
    不对、http 服务器没部署 —— 这些只有连一次才暴露。而 MCP 服务器是唯一
    一类由用户在 JSON 里自己配、我们只在启动那一刻才去连的依赖，配错了
    `lab serve` 只留一行 warning，用户不翻日志根本不知道工具为什么用不了。

    阻断语义：全部连不上才阻断。一台搜索服务器挂了不该让整个应用起不来 ——
    这和 manager 里「单台失败只跳过该台」是同一套判断。
    """
    import asyncio
    import concurrent.futures

    from lab.mcp import config as mcp_config
    from lab.mcp.manager import build_manager

    configs, problems = mcp_config.load_with_problems()
    if not configs:
        if problems:
            detail = "\n".join(f"· {item}" for item in problems)
            return CheckResult(
                "MCP 服务器",
                False,
                detail=f"配置文件里有 {len(problems)} 处问题",
                fix=f"检查 {mcp_config.servers_path()}：\n{detail}",
            )
        return CheckResult("MCP 服务器", True, detail="没有配置（不影响使用）")

    async def _probe() -> list[Any]:
        manager = build_manager(configs)
        await manager.start()
        try:
            return list(manager.diagnostics())
        finally:
            await manager.stop()

    try:
        diagnostics = asyncio.run(_probe())
    except RuntimeError:
        # 已经在事件循环里（未来若从 Web 端点调 doctor），换线程跑。
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            diagnostics = pool.submit(lambda: asyncio.run(_probe())).result()

    connected = [item for item in diagnostics if item.connected]
    broken = [item for item in diagnostics if not item.connected]
    total = len(diagnostics)

    if not broken:
        tools = sum(item.tool_count for item in connected)
        if total == 1:
            detail = f"已连上，共 {tools} 个工具"
        else:
            detail = f"{total} 台全部连上，共 {tools} 个工具"
        return CheckResult("MCP 服务器", True, detail=detail)

    lines: list[str] = []
    for item in broken:
        lines.append(f"· {item.label}（{item.server_id}）：{item.error}")
        if item.detail:
            lines.extend(f"  {line}" for line in item.detail.splitlines())

    if not connected:
        return CheckResult(
            "MCP 服务器",
            False,
            detail=f"{total} 台都连不上",
            fix="\n".join(lines)
            + "\n改好 mcp-servers.json 后重跑 lab doctor；暂时用不到就先设 enabled=false。",
        )

    # 部分失败**不能**标成 passed=True：那一支不打印 fix 明细，用户看到
    # 「2 台连不上」之后就没了 —— 哪台、为什么，全看不到。blocking=False
    # 才是「不影响整体但要看一眼」，和端口占用走的是同一支。
    return CheckResult(
        "MCP 服务器",
        False,
        blocking=False,
        detail=f"{len(connected)}/{total} 台可用，{len(broken)} 台连不上",
        fix="\n".join(lines) + "\n其余服务器不受影响，仍可正常使用。",
    )


def _check_concurrency() -> CheckResult:
    """uvicorn 会不会被环境变量改成多 worker。

    ## 为什么这是一项「检查」而不是一句文档

    写操作审批的登记处（`lab.agent.approval.ApprovalBroker`）是一张
    **进程内**的 `dict[str, asyncio.Future]`：SSE 那条协程在这里 `await`，
    用户点「允许一次」时，答复从**另一条 HTTP 连接**进来 `set_result()`。
    这条设计成立的前提是两者在同一个事件循环里 —— 也就是**必须单 worker**。

    多 worker 时 SSE 落在 A 进程、POST 落在 B 进程，B 的 `_pending` 里
    根本没有那个 id：`resolve()` 返回 `False`，端点安静地回一个
    `applied: false`，A 里的协程则一路等到 120 秒超时，按 `cancelled` 结束。
    用户看到的现象是「点了允许，转了两分钟圈，然后说操作被取消」——
    没有任何一行日志指向 worker 数，这类 bug 极难自查。

    ## 为什么检查环境变量而不是查进程数

    环境变量是**意图**，而且是唯一能在「还没启动」时就知道的线索。
    数进程要等 `lab serve` 起来之后才有意义，那时已经是另一个检查
    （端口）的领域了。这里报的是「你这么配会让审批坏掉」。

    ## 非阻断

    `lab serve` 现在显式钉住 `workers=1`（见 `serve.py` 的
    `_build_uvicorn_config`），环境变量在它下面完全不生效 —— 所以设了
    `WEB_CONCURRENCY=4` 也不会真的坏事，只是**意图和现实不一致**。
    标 `blocking=False`：不该拦着用户启动，但值得说一句。
    """
    from lab.app.serve import requested_worker_count

    wanted = requested_worker_count()
    if wanted <= 1:
        return CheckResult("并发进程数", True, detail="单 worker（审批要求）")

    from lab.app.serve import WORKER_ENV_VARS

    # 报出**实际设了的**那些变量名，而不是硬写第一个：用户可能设的是
    # UVICORN_WORKERS，看到提示里说 WEB_CONCURRENCY 会以为自己设错了地方。
    set_vars = [name for name in WORKER_ENV_VARS if os.environ.get(name, "").strip()]
    joined = " / ".join(set_vars) if set_vars else WORKER_ENV_VARS[0]
    return CheckResult(
        "并发进程数",
        False,
        detail=f"环境变量要求 {wanted} 个 worker（{joined}）",
        fix=(
            "lab serve 固定单 worker，这个变量在它下面不生效；请从环境里去掉 "
            f"{joined}。\n"
            "为什么不能多 worker：写操作审批的待审表是进程内的，SSE 和答复会落在"
            "不同进程，审批永远等不到答复，直到 120 秒超时被记成「已取消」。\n"
            "如果你是直接用 `uvicorn lab.api.main:app --workers N` 跑，请去掉 "
            "--workers（或设成 1）。"
        ),
        # 不阻断：lab serve 已经钉住单 worker，这个变量只影响「用户直接跑 uvicorn」。
        blocking=False,
    )


def _check_port(port: int) -> CheckResult:
    from lab.app.serve import port_is_free

    if port_is_free("127.0.0.1", port):
        return CheckResult("端口", True, detail=f"{port} 可用")
    return CheckResult(
        "端口",
        False,
        detail=f"{port} 已被占用",
        fix=f"lab serve --port {port + 1}（lab serve 也会自动往上找空闲端口）",
        # 端口被占不阻断启动：serve 会自动换一个。
        blocking=False,
    )


# ---------------------------------------------------------------- 入口


def _collect(port: int) -> Report:
    """按依赖顺序跑完所有检查。

    顺序是刻意的：先是「本地文件和配置」，再是「Docker」，再是「库」，
    最后是「外网」。用户从上往下读，第一个 ✗ 就是最该修的那一项 ——
    后面的失败往往是它的连锁反应（Docker 没开 -> 容器没有 -> 库连不上）。
    """
    report = Report()
    # 名字要在这里显式给出，不能靠 `check.__name__` 兜底：探针抛异常时
    # 用户看到的是 `✗ _check_database_connection：…` —— 把内部函数名
    # 甩到界面上，既看不懂也搜不到。
    checks: list[tuple[str, Callable[[], CheckResult]]] = [
        ("数据目录", _check_data_dir),
        ("配置文件", _check_env_file),
        ("前端产物", _check_web_assets),
        ("Docker 安装", _check_docker_cli),
        ("Docker 守护进程", _check_docker_daemon),
        ("数据库容器", _check_postgres_container),
        ("数据库连接", _check_database_connection),
        ("迁移版本", _check_migrations),
        ("模型来源", _check_models),
        ("MCP 服务器", _check_mcp_servers),
        ("并发进程数", _check_concurrency),
        ("端口", lambda: _check_port(port)),
    ]
    for name, check in checks:
        report.results.append(_safe(name, check))
    return report


def _print_report(report: Report) -> None:
    out.head("环境诊断")
    for result in report.results:
        if result.passed:
            out.ok(result.name + (f"：{result.detail}" if result.detail else ""))
        elif result.blocking:
            out.fail(result.name + (f"：{result.detail}" if result.detail else ""))
            if result.fix:
                out.detail(result.fix.splitlines())
        else:
            # 非阻断（比如端口被占）：用警告符号，避免用户以为整体跑不起来。
            out.warn(result.name + (f"：{result.detail}" if result.detail else ""))
            if result.fix:
                out.detail(result.fix.splitlines())

    out.head("结论")
    blocking = report.blocking_failures
    if not blocking:
        warnings = report.failed
        if warnings:
            out.ok("核心功能可用（有 1 项非关键问题，见上面标 ! 的行）")
        else:
            out.ok("全部通过，可以 lab serve")
        return
    out.fail(f"{len(blocking)} 项需要处理，修好后再跑一次 lab doctor")
    out.info("第一个 ✗ 通常就是根因，后面的失败多是它的连锁反应", level=2)


def run_doctor(args: argparse.Namespace) -> int:
    port = int(getattr(args, "port", 8000))
    report = _collect(port)
    _print_report(report)
    return 0 if report.ok else 1


__all__ = ["CheckResult", "Report", "run_doctor"]

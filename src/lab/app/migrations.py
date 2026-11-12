"""W8-A3/A4：数据库迁移的程序化调用。

`lab serve` 和 `lab doctor` 都需要「看到 head / 把库升到 head」，但用户不该
被要求先 `uv run alembic upgrade head` —— 那是开发者的命令。所以这里把
alembic 包成一个函数调用。

**不走 `alembic.ini`**：文件在 wheel 里不存在（只有检出才有），而
`alembic.config.Config` 允许完全用代码配置。实测 `Config()`（不带 ini）
是可用的 —— `alembic/env.py` 里 `if config.config_file_name is not None:`
那层判断正是为这种情况留的（否则 `fileConfig(None)` 会抛）。

**同步而不是 async**：`alembic/env.py` 的 `run_migrations_online()` 内部
自己 `asyncio.run(...)`。如果从已经在跑的事件循环里调它，会得到
`RuntimeError: asyncio.run() cannot be called from a running event loop`。
所以本模块的三个函数都是**同步**的，且约定必须在 `uvicorn.Server.run()` /
`asyncio.run()` 之前调用 —— `serve.py` 就是这么安排的。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from lab import paths

#: `lab doctor` 里查迁移版本用的超时。连本机 Postgres 3 秒足够，
#: 慢说明网络/Docker 端口转发有问题，那时该报「连不上」而不是无限等。
_MIGRATION_CHECK_TIMEOUT_S = 3


@dataclass(frozen=True)
class MigrationState:
    """当前库的迁移状态。值都是 revision 字符串，`None` 表示不知道。"""

    #: 库里记录的版本；空库（没跑过任何迁移）是 `None`，但是**连上了**。
    current: str | None
    #: 迁移脚本里的最新版本（`alembic heads` 的结果）。
    head: str | None
    #: 连库/读版本是否成功。`False` 时 `message` 里有原因。
    reachable: bool
    #: 失败原因或状态描述，直接给用户看。
    message: str = ""

    @property
    def up_to_date(self) -> bool:
        """库已经是最新版本。

        注意空库不算 up_to_date：`current is None` 而 `head` 有值时返回 False，
        于是 `lab serve` 会去跑一次 upgrade —— 这正是想要的（第一次运行）。
        """
        return self.reachable and self.current is not None and self.current == self.head


@dataclass(frozen=True)
class UpgradeResult:
    ok: bool
    #: 是否本来就已经是最新（没做事）。`lab init` 用它决定打印哪句话。
    already_current: bool = False
    head: str | None = None
    message: str = ""


def _alembic_config(migrations: Path) -> object:
    """构造一个只设置了 `script_location` 的 alembic Config。

    返回类型标 `object` 而不是 `Config`：`alembic` 只在函数内部 import，
    模块顶层保持轻量（`lab doctor --help` 不该为此加载 alembic）。
    """
    from alembic.config import Config

    config = Config()
    # `script_location` 必须是**绝对路径**：alembic 会把它当成相对当前工作目录
    # 的路径来解析，而用户可能在任何目录下敲 `lab serve`。
    config.set_main_option("script_location", str(migrations.resolve()))
    return config


def head_revision(migrations: Path) -> str | None:
    """迁移脚本里的最新版本号；读不到返回 `None`。

    只读文件、不连库。`lab doctor` 先用它拿到目标值，再去问库当前在哪。
    """
    try:
        from alembic.script import ScriptDirectory

        script = ScriptDirectory.from_config(_alembic_config(migrations))  # type: ignore[arg-type]
        heads = script.get_heads()
    except Exception:  # noqa: BLE001 - 目录不存在/多个 head 都归为「读不到」
        # 多个 head（分支未合并）时说明仓库状态坏了，对用户来说等价于「不知道最新是啥」。
        return None
    if len(heads) != 1:
        return None
    return str(heads[0])


def _database_url() -> str:
    """数据库 URL，**不构造完整 Settings**。

    为什么不能直接 `get_settings().database_url`：`Settings.llm_api_key`
    是必填的，而 `init` 之后、用户填入 key 之前那个字段就是空的 ——
    可 `database_url` 自己有默认值，读它不需要 key。

    实测的坏形态：装完 wheel 还没 `lab init` 时跑 `lab doctor`，本来应该
    平静地说「数据目录不存在，去跑 lab init」，实际却在「数据库连接」和
    「迁移版本」两行各抛一次
    `ValidationError: LLM_API_KEY Field required`，
    还被标成「这是程序自身的问题，请反馈」—— 把用户的配置状态说成了 bug。

    所以这里单独取：先看真实环境变量，再看 `.env` 文件，最后才落到默认值。
    `.env` 用手工解析而不是 `Settings`，理由同上（不能因为别的字段没填就失败）。
    """
    from lab.core.config import Settings

    field = Settings.model_fields["database_url"]
    default = field.default
    assert isinstance(default, str)  # noqa: S101 - 见下：这是模块内不变量

    env_value = os.environ.get("DATABASE_URL", "").strip()
    if env_value:
        return env_value

    env_path = paths.env_file()
    try:
        text = env_path.read_text(encoding="utf-8")
    except OSError:
        return default
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip() == "DATABASE_URL":
            cleaned = value.strip().strip("\"'")
            return cleaned or default
    return default


def check_state(migrations: Path, *, database_url: str | None = None) -> MigrationState:
    """连库读当前版本，同时算出 head。

    **用同步的 psycopg 驱动**：`Settings.database_url` 是
    `postgresql+psycopg://`，同一个 URL 同步和异步都能用（psycopg3 的特性）。
    所以这里 `create_engine` 不需要转换成 async 形态，也就不需要进事件循环。
    """
    head = head_revision(migrations)

    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    url = database_url or _database_url()
    engine = create_engine(
        url,
        poolclass=NullPool,
        # 连不上时不要重试 —— 这里只需要一个明确的「连不上」。
        connect_args={"connect_timeout": _MIGRATION_CHECK_TIMEOUT_S},
    )
    try:
        from alembic.runtime.migration import MigrationContext

        with engine.connect() as conn:
            current = MigrationContext.configure(conn).get_current_revision()
    except Exception as exc:  # noqa: BLE001 - 任何连库失败都归一成「连不上」
        # 异常类型太多（`OperationalError` / `psycopg.OperationalError` /
        # `sqlalchemy.exc.InterfaceError` ...），对用户来说都是同一件事。
        return MigrationState(
            current=None,
            head=head,
            reachable=False,
            message=f"连不上数据库：{type(exc).__name__}: {exc}".strip(),
        )
    finally:
        engine.dispose()

    return MigrationState(current=current, head=head, reachable=True)


def upgrade_to_head(*, compose: Path | None = None, migrations: Path) -> UpgradeResult:
    """把库升到 head。

    `compose` 参数目前只用来拼错误信息里的建议命令，不参与迁移本身 ——
    留这个参数是为了让调用方不必自己拼那句话（它需要知道 compose 在哪）。

    失败**不抛异常**：调用方对失败的处理各不相同（`lab init` 只警告、
    `lab serve` 要退出），抛异常会逼它们都写 try/except。
    """
    state = check_state(migrations)
    if not state.reachable:
        return UpgradeResult(ok=False, head=state.head, message=state.message)
    if state.up_to_date:
        return UpgradeResult(ok=True, already_current=True, head=state.head)

    try:
        from alembic import command

        command.upgrade(_alembic_config(migrations), "head")  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001 - alembic 的异常层级很宽
        detail = str(exc).strip().splitlines()
        first = detail[0] if detail else type(exc).__name__
        return UpgradeResult(ok=False, head=state.head, message=f"{type(exc).__name__}: {first}")

    return UpgradeResult(ok=True, head=state.head)


__all__ = [
    "MigrationState",
    "UpgradeResult",
    "check_state",
    "head_revision",
    "upgrade_to_head",
]

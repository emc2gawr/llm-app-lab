"""alembic 的程序化调用：不带 `alembic.ini`，`Config()` 只设 `script_location`（wheel 里没有 ini）。

`alembic/env.py` 内部自己 `asyncio.run()`，所以这里全同步，必须在 uvicorn/asyncio.run 之前调用。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from lab import paths

#: 查迁移版本的超时：连本机 Postgres 3 秒足够，慢就该报「连不上」而不是无限等。
_MIGRATION_CHECK_TIMEOUT_S = 3


@dataclass(frozen=True)
class MigrationState:
    """当前库的迁移状态。值都是 revision 字符串，`None` 表示不知道。"""

    #: 库里记录的版本；空库（没跑过任何迁移）是 `None`，但是**连上了**。
    current: str | None
    head: str | None
    #: 连库/读版本是否成功。`False` 时 `message` 里有原因。
    reachable: bool
    message: str = ""

    @property
    def up_to_date(self) -> bool:
        """库已是最新版本；空库（`current is None`）不算，首次运行会去跑一次 upgrade。"""
        return self.reachable and self.current is not None and self.current == self.head


@dataclass(frozen=True)
class UpgradeResult:
    ok: bool
    #: 是否本来就已经是最新（没做事）。`lab init` 用它决定打印哪句话。
    already_current: bool = False
    head: str | None = None
    message: str = ""


def _alembic_config(migrations: Path) -> object:
    """构造只设 `script_location` 的 alembic Config；返回 `object` 以保持模块顶层不 import alembic。"""
    from alembic.config import Config

    config = Config()
    # script_location 必须绝对路径：alembic 按当前工作目录解析它，而用户可能在任意目录启动。
    config.set_main_option("script_location", str(migrations.resolve()))
    return config


def head_revision(migrations: Path) -> str | None:
    """迁移脚本里的最新版本号；只读文件不连库，读不到返回 `None`。"""
    try:
        from alembic.script import ScriptDirectory

        script = ScriptDirectory.from_config(_alembic_config(migrations))  # type: ignore[arg-type]
        heads = script.get_heads()
    except Exception:  # noqa: BLE001 - 目录不存在/多个 head 都归为「读不到」
        return None
    if len(heads) != 1:
        return None
    return str(heads[0])


def _database_url() -> str:
    """数据库 URL，**不构造完整 Settings** —— 那会校验整个 `.env`，把没跑 `lab init` 报成「程序 bug」。"""
    from lab.core.config import Settings

    field = Settings.model_fields["database_url"]
    default = field.default
    assert isinstance(default, str)  # noqa: S101 - 模块内不变量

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
    """连库读当前版本并算出 head；用同步 psycopg 驱动，不进事件循环。"""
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
        # 连库失败类型太多（OperationalError / InterfaceError ...），对用户都是同一件事。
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
    """把库升到 head，幂等：已到 head 直接返回；失败不抛异常，由调用方决定警告还是退出。"""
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

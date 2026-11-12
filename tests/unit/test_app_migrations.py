"""W8-A4：`lab.app.migrations` 的契约。

这个模块只有三件事，但每件都容易做错，而且错了以后的表现都在「很远的地方」：

1. **head 读不出来**时若返回空串而不是 `None`，`lab doctor` 会说「已是最新」；
2. **连不上库**时若抛异常，`lab serve` 会在迁移这一步崩掉，而不是给一句
   「Docker 没开」；
3. **空库**若被判成 up_to_date，第一次 `lab serve` 就不会建表，第一个请求 500。

第 3 条尤其是这类代码的经典 bug：`current is None` 和 `current == head` 在
「都返回 None」时会误判相等。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lab.app import migrations as mg

REPO_MIGRATIONS = Path(__file__).resolve().parents[2] / "alembic"


# ---------------------------------------------------------------- MigrationState


def test_up_to_date_requires_a_known_current_revision() -> None:
    """空库（`current=None`）**不算**最新 —— 否则第一次 serve 就不建表了。"""
    assert mg.MigrationState(current=None, head="w5_0003", reachable=True).up_to_date is False


def test_up_to_date_requires_reachable() -> None:
    """连不上时不能因为「两个都是 None」被判成最新。"""
    state = mg.MigrationState(current=None, head=None, reachable=False)
    assert state.up_to_date is False


def test_up_to_date_true_only_when_equal() -> None:
    assert mg.MigrationState(current="w5_0003", head="w5_0003", reachable=True).up_to_date is True


def test_up_to_date_false_when_behind() -> None:
    assert mg.MigrationState(current="w5_0002", head="w5_0003", reachable=True).up_to_date is False


# ---------------------------------------------------------------- head_revision


def test_head_revision_reads_the_repo_migrations() -> None:
    """仓库里的迁移目录必须能被读出唯一 head —— 这是 `lab serve` 的目标版本。"""
    head = mg.head_revision(REPO_MIGRATIONS)
    assert head is not None
    assert isinstance(head, str)
    assert head


def test_head_revision_returns_none_for_missing_dir(tmp_path: Path) -> None:
    """目录不存在时返回 None 而不是抛 —— 调用方据此报「迁移脚本缺失」。"""
    assert mg.head_revision(tmp_path / "nope") is None


def test_head_revision_returns_none_for_dir_without_env(tmp_path: Path) -> None:
    (tmp_path / "versions").mkdir()
    assert mg.head_revision(tmp_path) is None


def test_head_revision_returns_none_for_multiple_heads(tmp_path: Path) -> None:
    """两个未合并的 head 说明仓库状态坏了。对用户来说等价于「不知道最新是啥」，
    所以返回 None 而不是随便挑一个（挑错了就会把库升到一半）。"""
    (tmp_path / "versions").mkdir(parents=True)
    (tmp_path / "env.py").write_text("", encoding="utf-8")
    (tmp_path / "script.py.mako").write_text("", encoding="utf-8")
    for name in ("a_0001", "b_0001"):
        (tmp_path / "versions" / f"{name}_init.py").write_text(
            f'"""init"""\n\nrevision = "{name}"\ndown_revision = None\n',
            encoding="utf-8",
        )
    assert mg.head_revision(tmp_path) is None


# ---------------------------------------------------------------- check_state


def test_check_state_reports_unreachable_without_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    """连不上库必须变成一条**数据**，不是异常 —— `lab doctor` 要能继续往下检查。"""
    state = mg.check_state(REPO_MIGRATIONS, database_url="postgresql+psycopg://x:y@127.0.0.1:1/z")
    assert state.reachable is False
    assert state.current is None
    assert "连不上数据库" in state.message


def test_check_state_includes_head_even_when_unreachable() -> None:
    """连不上时也要给出 head：报告里可以说「目标版本是 X，但读不到当前版本」。"""
    state = mg.check_state(REPO_MIGRATIONS, database_url="postgresql+psycopg://x:y@127.0.0.1:1/z")
    assert state.head is not None


def test_check_state_message_names_the_exception_type() -> None:
    """消息里带异常类型名，是为了让用户/我们能把「端口没开」和「密码错」分开。"""
    state = mg.check_state(REPO_MIGRATIONS, database_url="postgresql+psycopg://x:y@127.0.0.1:1/z")
    assert ":" in state.message


# ---------------------------------------------------------------- upgrade_to_head


def test_upgrade_returns_failure_without_raising_when_unreachable() -> None:
    """`lab init` 常在 Docker 没启动时跑；那里只警告，不能抛。"""
    result = mg.upgrade_to_head(
        migrations=REPO_MIGRATIONS,
        compose=Path("/repo/compose.yaml"),
    )
    # 默认 DATABASE_URL 在 CI/本机都指向 127.0.0.1:5432。若恰好有库在跑，
    # 这条会成功 —— 那样也算对（它确实升上去了）。只断言「不抛且结构完整」。
    assert isinstance(result.ok, bool)
    assert isinstance(result.already_current, bool)


def test_upgrade_unreachable_path_is_exercised(monkeypatch: pytest.MonkeyPatch) -> None:
    """强制走「连不上」分支，验证它返回 ok=False 且带 message（不抛）。"""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x:y@127.0.0.1:1/z")
    from lab.core.config import get_settings

    get_settings.cache_clear()
    try:
        result = mg.upgrade_to_head(migrations=REPO_MIGRATIONS)
        assert result.ok is False
        assert "连不上数据库" in result.message
    finally:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        get_settings.cache_clear()


def test_upgrade_swallows_alembic_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """alembic 抛异常时要变成 `UpgradeResult(ok=False)`。

    理由：调用方（`lab init` 只警告、`lab serve` 要退出）对失败的处理不同，
    抛异常会逼它们都写 try/except，且漏掉一个就崩在用户面前。
    """
    monkeypatch.setattr(
        mg,
        "check_state",
        lambda *_a, **_k: mg.MigrationState(current="old", head="new", reachable=True),
    )

    import alembic.command as alembic_command

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("迁移脚本语法错误")

    monkeypatch.setattr(alembic_command, "upgrade", boom)
    result = mg.upgrade_to_head(migrations=REPO_MIGRATIONS)
    assert result.ok is False
    assert "迁移脚本语法错误" in result.message


def test_upgrade_skips_work_when_already_current(monkeypatch: pytest.MonkeyPatch) -> None:
    """已经最新时**不调用** alembic —— 每次启动都跑一遍 upgrade 是浪费，
    而且会在日志里留下「什么都没做」的噪音。"""
    monkeypatch.setattr(
        mg,
        "check_state",
        lambda *_a, **_k: mg.MigrationState(current="w5_0003", head="w5_0003", reachable=True),
    )
    called: list[object] = []

    import alembic.command as alembic_command

    monkeypatch.setattr(alembic_command, "upgrade", lambda *a, **k: called.append(a))
    result = mg.upgrade_to_head(migrations=REPO_MIGRATIONS)
    assert result.ok is True
    assert result.already_current is True
    assert called == []


def test_upgrade_reports_success_when_it_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        mg,
        "check_state",
        lambda *_a, **_k: mg.MigrationState(current="old", head="new", reachable=True),
    )

    import alembic.command as alembic_command

    monkeypatch.setattr(alembic_command, "upgrade", lambda *a, **k: None)
    result = mg.upgrade_to_head(migrations=REPO_MIGRATIONS)
    assert result.ok is True
    assert result.already_current is False
    assert result.head == "new"


# ---------------------------------------------------------------- _alembic_config


def test_alembic_config_uses_absolute_script_location(tmp_path: Path) -> None:
    """**必须是绝对路径**：alembic 会把相对路径按当前工作目录解析，
    而用户可能在任何目录下敲 `lab serve`。"""
    config = mg._alembic_config(tmp_path)
    value = config.get_main_option("script_location")  # type: ignore[attr-defined]
    assert Path(str(value)).is_absolute()


def test_alembic_config_does_not_need_an_ini_file() -> None:
    """wheel 里没有 alembic.ini，所以 Config 必须能裸构造。

    `alembic/env.py` 里那层 `if config.config_file_name is not None:` 正是
    为这种情况留的（见 alembic/env.py:30 附近）。
    """
    config = mg._alembic_config(REPO_MIGRATIONS)
    assert config.config_file_name is None  # type: ignore[attr-defined]


def test_database_url_does_not_require_the_llm_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """没有 `LLM_API_KEY` 时也要能算出数据库 URL。

    错的形态（实测抓到）：装完 wheel 还没 `lab init` 就跑 `lab doctor`，
    「数据库连接」和「迁移版本」两行各抛一次
    `ValidationError: LLM_API_KEY Field required`，还被标成
    「这是程序自身的问题，请反馈」。可 `database_url` 本来就有默认值，
    读它凭什么要求 key 先填好 —— 用户此刻根本没到那一步。
    """
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(mg.paths, "env_file", lambda: tmp_path / "missing.env")

    assert mg._database_url() == "postgresql+psycopg://llm:llm_dev_pw@127.0.0.1:5432/llm"


def test_database_url_reads_dotenv_without_building_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`.env` 里的 `DATABASE_URL` 要生效，且同样不能连带要求 `LLM_API_KEY`。"""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "LLM_API_KEY=\nDATABASE_URL=postgresql+psycopg://u:p@db:5555/x\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mg.paths, "env_file", lambda: env)

    assert mg._database_url() == "postgresql+psycopg://u:p@db:5555/x"


def test_database_url_prefers_the_real_env_var(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """真实环境变量优先于 `.env` —— 容器和 CI 都靠这个覆盖。"""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://env:env@h:1/e")
    env = tmp_path / ".env"
    env.write_text("DATABASE_URL=postgresql+psycopg://file:file@h:2/f\n", encoding="utf-8")
    monkeypatch.setattr(mg.paths, "env_file", lambda: env)

    assert mg._database_url() == "postgresql+psycopg://env:env@h:1/e"


def test_database_url_falls_back_when_dotenv_has_no_database_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`.env` 存在、但压根没写 `DATABASE_URL` 时退到默认值。

    这是最常见的一种手改结果：用户从模板里删掉一行，或者模板版本较老。
    不能因为「文件读到了」就当成「配置读到了」而返回空串 —— 那会让
    `create_engine("")` 抛一个和真实原因无关的异常。
    """
    monkeypatch.delenv("DATABASE_URL", raising=False)
    env = tmp_path / ".env"
    env.write_text("LLM_API_KEY=sk-x\nEMBEDDING_PROVIDER=hash\n", encoding="utf-8")
    monkeypatch.setattr(mg.paths, "env_file", lambda: env)

    assert mg._database_url() == "postgresql+psycopg://llm:llm_dev_pw@127.0.0.1:5432/llm"


def test_database_url_skips_comments_and_broken_lines(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`.env` 里的注释行、没有等号的行不能让解析器误判。"""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "# DATABASE_URL=postgresql+psycopg://commented:out@h:1/wrong\n"
        "这一行没有等号\n"
        "\n"
        "DATABASE_URL=postgresql+psycopg://real:one@h:2/right\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mg.paths, "env_file", lambda: env)

    assert mg._database_url() == "postgresql+psycopg://real:one@h:2/right"


def test_database_url_ignores_quotes_and_blank_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`DATABASE_URL=""` 是「显式留空」，要退到默认值而不是连一个空 URL。"""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    env = tmp_path / ".env"
    env.write_text('DATABASE_URL=""\n', encoding="utf-8")
    monkeypatch.setattr(mg.paths, "env_file", lambda: env)

    assert mg._database_url().startswith("postgresql+psycopg://")

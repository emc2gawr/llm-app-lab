"""W8-A3：`lab.app.init` 的契约。

三条容易做错、且错了以后「看起来都是成功的」：

1. **不幂等**：第二次跑把用户已经填好 key 的 `.env` 覆盖成模板 -> 用户以为
   配置丢了（确实丢了）。
2. **写 CRLF**：Windows 上 `write_text` 默认 CRLF，配置能用但后续 diff /
   与 `.env.example` 对不上。
3. **Docker 没启动时返回非 0**：`lab init` 的常见用法恰恰是「先建目录配置，
   等会儿再 serve」，这时候连不上库是预期内的，不该判失败。

另外 `--data-dir` 的效果必须真的落在这个目录上（而不是「建了默认目录再报错」）。
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from lab import paths
from lab.app import init as init_mod


def _args(**kwargs: object) -> argparse.Namespace:
    defaults: dict[str, object] = {"data_dir": None, "no_migrate": True}
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """把数据目录指到 tmp_path，并让 `.env` 落在那里。

    同时把 `compose_file()` 指到一个不存在的路径，确保迁移那一步走
    「找不到 compose.yaml」的短路分支 —— 这些测试不碰 Docker。
    """
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)
    data_dir = tmp_path / "labdata"
    monkeypatch.setattr(paths, "app_data_dir", lambda: data_dir)
    monkeypatch.setattr(paths, "env_file", lambda: data_dir / ".env")
    monkeypatch.setattr(paths, "compose_file", lambda: tmp_path / "no-compose.yaml")
    return data_dir


# ---------------------------------------------------------------- 目录


def test_init_creates_data_dir_and_uploads(
    sandbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = init_mod.run_init(_args())
    assert code == 0
    assert sandbox.is_dir()
    assert (sandbox / "uploads").is_dir()
    assert "数据目录已创建" in capsys.readouterr().out


def test_init_is_idempotent_for_directories(
    sandbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """第二次跑要说出「已存在」而不是再说一遍「已创建」——
    否则用户看不出这次到底做了什么。"""
    init_mod.run_init(_args())
    capsys.readouterr()
    code = init_mod.run_init(_args())
    assert code == 0
    assert "数据目录已存在" in capsys.readouterr().out


def test_init_returns_zero_even_when_directories_already_exist(sandbox: Path) -> None:
    sandbox.mkdir(parents=True)
    assert init_mod.run_init(_args()) == 0


# ---------------------------------------------------------------- .env


def test_init_writes_env_with_empty_api_key_placeholder(sandbox: Path) -> None:
    """模板里 `LLM_API_KEY=` 必须是空值：填一个假值会让用户以为已经配好了。"""
    init_mod.run_init(_args())
    text = (sandbox / ".env").read_text(encoding="utf-8")
    assert "LLM_API_KEY=\n" in text
    assert "LLM_BASE_URL=https://api.deepseek.com" in text
    assert "DATABASE_URL=postgresql+psycopg://llm:llm_dev_pw@127.0.0.1:5432/llm" in text


def test_init_never_overwrites_existing_env(
    sandbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """**最重要的一条**：用户已经填好 key，第二次 `lab init` 不能把配置抹掉。"""
    sandbox.mkdir(parents=True)
    env_path = sandbox / ".env"
    env_path.write_text("LLM_API_KEY=sk-real-key\n", encoding="utf-8")

    init_mod.run_init(_args())

    assert env_path.read_text(encoding="utf-8") == "LLM_API_KEY=sk-real-key\n"
    assert "已存在，跳过" in capsys.readouterr().out


def test_init_writes_lf_not_crlf(sandbox: Path) -> None:
    """Windows 上默认 CRLF；统一 LF 才能和 `.env.example` 直接 diff。"""
    init_mod.run_init(_args())
    raw = (sandbox / ".env").read_bytes()
    assert b"\r\n" not in raw


def test_init_env_template_uses_hash_embedding_by_default(sandbox: Path) -> None:
    """默认 `hash` 而不是 `api`：第一次用的人通常没有 DashScope key，
    用 api 会让「零配置启动」失败在第一次上传文档时。"""
    init_mod.run_init(_args())
    assert "EMBEDDING_PROVIDER=hash" in (sandbox / ".env").read_text(encoding="utf-8")


def test_init_points_to_next_step_when_key_blank(
    sandbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    init_mod.run_init(_args())
    captured = capsys.readouterr().out
    assert "填入 LLM_API_KEY" in captured
    assert "lab serve" in captured


def test_init_says_serve_directly_when_key_present(
    sandbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """key 已经填好时不要再让用户去「填 key」—— 那是错的下一步。"""
    sandbox.mkdir(parents=True)
    (sandbox / ".env").write_text("LLM_API_KEY=sk-real\n", encoding="utf-8")
    init_mod.run_init(_args())
    captured = capsys.readouterr().out
    assert "直接运行 lab serve" in captured


# ---------------------------------------------------------------- --data-dir


def test_data_dir_argument_overrides_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`--data-dir` 通过设置 `LAB_DATA_DIR` 生效 —— 那条链路上所有函数都会跟着变，
    不需要给每个函数加参数（加了还容易漏）。"""
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)
    custom = tmp_path / "custom"
    init_mod.run_init(_args(data_dir=str(custom)))
    # 副作用会留在本进程里，这正是我们想要的（进程马上退出）。
    try:
        assert paths.app_data_dir() == custom
    finally:
        monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)


def test_no_data_dir_does_not_set_the_env_var(
    monkeypatch: pytest.MonkeyPatch, sandbox: Path
) -> None:
    """不传 `--data-dir` 时不许动环境变量：设成空串会让 paths 走到「显式覆盖但为空」的
    歧义分支（A1 里特意把空串归一成 None，这里不该重新引入）。"""
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)
    init_mod.run_init(_args())
    import os

    assert os.environ.get(paths.DATA_DIR_ENV) is None


# ---------------------------------------------------------------- 迁移


def test_no_migrate_skips_database_entirely(
    monkeypatch: pytest.MonkeyPatch, sandbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--no-migrate` 时不许调用任何 docker / alembic。"""
    calls: list[str] = []
    monkeypatch.setattr(init_mod.migrations_mod, "upgrade_to_head", lambda **k: calls.append("up"))
    monkeypatch.setattr(init_mod.docker_mod, "docker_cli", lambda: calls.append("cli"))

    init_mod.run_init(_args(no_migrate=True))

    assert calls == []
    assert "已跳过数据库迁移" in capsys.readouterr().out


def test_migrate_warns_when_compose_missing(
    sandbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """找不到 compose.yaml 时只警告 —— 这是「装的是不完整 wheel」的信号，
    但目录和 `.env` 已经建好了，不该判失败。"""
    code = init_mod.run_init(_args(no_migrate=False))
    assert code == 0
    assert "找不到 compose.yaml" in capsys.readouterr().out


def test_migrate_warns_when_docker_missing(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Docker 没装时只警告、返回 0：init 的职责是准备好配置，不是要求环境完备。"""
    compose = tmp_path / "compose.yaml"
    compose.write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(paths, "compose_file", lambda: compose)
    monkeypatch.setattr(init_mod.docker_mod, "docker_cli", lambda: None)

    code = init_mod.run_init(_args(no_migrate=False))

    assert code == 0
    assert "未检测到 Docker" in capsys.readouterr().out


def test_migrate_warns_when_daemon_down(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    compose = tmp_path / "compose.yaml"
    compose.write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(paths, "compose_file", lambda: compose)
    monkeypatch.setattr(init_mod.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(init_mod.docker_mod, "daemon_running", lambda: False)

    code = init_mod.run_init(_args(no_migrate=False))

    assert code == 0
    captured = capsys.readouterr().out
    assert "Docker 守护进程未运行" in captured


def test_migrate_reports_success_path(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    compose = tmp_path / "compose.yaml"
    compose.write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(paths, "compose_file", lambda: compose)
    monkeypatch.setattr(init_mod.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(init_mod.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(
        init_mod.migrations_mod,
        "upgrade_to_head",
        lambda **k: init_mod.migrations_mod.UpgradeResult(ok=True, head="w5_0003"),
    )

    init_mod.run_init(_args(no_migrate=False))

    assert "数据库已迁移到 w5_0003" in capsys.readouterr().out


def test_migrate_reports_already_current(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    compose = tmp_path / "compose.yaml"
    compose.write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(paths, "compose_file", lambda: compose)
    monkeypatch.setattr(init_mod.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(init_mod.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(
        init_mod.migrations_mod,
        "upgrade_to_head",
        lambda **k: init_mod.migrations_mod.UpgradeResult(
            ok=True, already_current=True, head="w5_0003"
        ),
    )

    init_mod.run_init(_args(no_migrate=False))

    assert "数据库已是最新" in capsys.readouterr().out


def test_migrate_failure_still_returns_zero(
    monkeypatch: pytest.MonkeyPatch,
    sandbox: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """迁移失败也返回 0：目录和配置已经好了，用户重跑一次即可。
    返回非 0 会让 `lab init && lab serve` 断掉，而 serve 本来会自己再试一次。"""
    compose = tmp_path / "compose.yaml"
    compose.write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(paths, "compose_file", lambda: compose)
    monkeypatch.setattr(init_mod.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(init_mod.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(
        init_mod.migrations_mod,
        "upgrade_to_head",
        lambda **k: init_mod.migrations_mod.UpgradeResult(ok=False, message="连不上数据库"),
    )

    code = init_mod.run_init(_args(no_migrate=False))

    assert code == 0
    captured = capsys.readouterr().out
    assert "数据库迁移失败" in captured
    assert "lab serve" in captured


# ---------------------------------------------------------------- _llm_key_is_blank


def test_blank_key_detected(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("LLM_API_KEY=\n", encoding="utf-8")
    assert init_mod._llm_key_is_blank(env) is True


def test_present_key_detected(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("LLM_API_KEY=sk-abc\n", encoding="utf-8")
    assert init_mod._llm_key_is_blank(env) is False


def test_missing_key_counts_as_blank(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("LLM_BASE_URL=https://x\n", encoding="utf-8")
    assert init_mod._llm_key_is_blank(env) is True


def test_missing_file_counts_as_blank(tmp_path: Path) -> None:
    assert init_mod._llm_key_is_blank(tmp_path / "nope.env") is True


def test_commented_key_does_not_count(tmp_path: Path) -> None:
    """注释掉的 `# LLM_API_KEY=xxx` 不是配置 —— 这条防的是「模板里那行注释被当成已填」。"""
    env = tmp_path / ".env"
    env.write_text("# LLM_API_KEY=sk-abc\n", encoding="utf-8")
    assert init_mod._llm_key_is_blank(env) is True


def test_quoted_empty_value_counts_as_blank(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text('LLM_API_KEY=""\n', encoding="utf-8")
    assert init_mod._llm_key_is_blank(env) is True


def test_key_with_spaces_around_equals(tmp_path: Path) -> None:
    """`LLM_API_KEY = sk-abc` 这种写法 pydantic-settings 也认，这里要跟上。"""
    env = tmp_path / ".env"
    env.write_text("LLM_API_KEY = sk-abc\n", encoding="utf-8")
    assert init_mod._llm_key_is_blank(env) is False


def test_lines_without_equals_are_skipped(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("GARBAGE LINE\n\nLLM_API_KEY=sk-abc\n", encoding="utf-8")
    assert init_mod._llm_key_is_blank(env) is False

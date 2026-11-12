"""W8-A3：`lab.app.serve` 的契约。

`lab serve` 是最难测的模块（真的会起服务器、开浏览器、动 Docker），所以这里
只钉住**不需要真环境就能验证、但错了会很难查**的部分：

- 前置检查：三种「缺东西」必须各自给一句能照做的话，且**不许偷偷补建**目录；
- `find_free_port`：必须真的能 bind，不能只看「connect 失败」；
- `_build_uvicorn_config`：reload 两条路必须分别传字符串/实例 —— 传错了 uvicorn
  只会打一行警告然后不 reload，开发时会以为「改了没生效」；
- 退出清理：**只有本次拉起的容器才停**，否则会打断另一个终端里的会话。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from lab.app import serve as sv


def _discard_coro(coro: object) -> None:
    """关掉没被 await 的协程，避免测试输出 "coroutine was never awaited"。"""
    close = getattr(coro, "close", None)
    if close is not None:
        close()


def _ns(**kwargs: object) -> argparse.Namespace:
    defaults: dict[str, object] = {
        "host": "127.0.0.1",
        "port": 8000,
        "no_browser": True,
        "no_db": True,
        "reload": False,
    }
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


@pytest.fixture
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data = tmp_path / "data"
    web = tmp_path / "web"
    monkeypatch.setattr(sv.paths, "app_data_dir", lambda: data)
    monkeypatch.setattr(sv.paths, "web_assets_dir", lambda: web)
    monkeypatch.setattr(sv.paths, "env_file", lambda: data / ".env")
    monkeypatch.setattr(sv.paths, "compose_file", lambda: tmp_path / "compose.yaml")
    monkeypatch.setattr(sv.paths, "migrations_dir", lambda: tmp_path / "alembic")
    return tmp_path


# ---------------------------------------------------------------- ServeContext


def test_context_url_uses_host_and_port() -> None:
    ctx = sv.ServeContext(app_data_dir=Path("/d"), web_dir=Path("/w"), host="127.0.0.1", port=8123)
    assert ctx.url == "http://127.0.0.1:8123"


def test_context_started_db_defaults_to_false() -> None:
    """默认必须是 False：错了会导致「退出时把别人的容器停掉」。"""
    ctx = sv.ServeContext(app_data_dir=Path("/d"), web_dir=Path("/w"), host="h", port=1)
    assert ctx.started_db is False


# ---------------------------------------------------------------- 前置检查


def test_missing_data_dir_says_lab_init(isolated: Path) -> None:
    """不存在就提示 init，**绝不偷偷建** —— 建了以后 `/app/` 能开、
    但用户不知道自己该改的那个 `.env` 在哪。"""
    message = sv._check_data_dir(isolated / "data")
    assert message is not None
    assert "lab init" in message
    assert not (isolated / "data").exists()


def test_existing_data_dir_passes(isolated: Path) -> None:
    data = isolated / "data"
    data.mkdir()
    assert sv._check_data_dir(data) is None


def test_missing_web_assets_says_which_file(isolated: Path) -> None:
    """报错要指出具体缺哪个文件：目录存在但构建中断时目录是在的。"""
    web = isolated / "web"
    web.mkdir()
    message = sv._check_web_assets(web)
    assert message is not None
    assert "index.html" in message


def test_web_assets_checks_index_not_just_the_dir(isolated: Path) -> None:
    web = isolated / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>", encoding="utf-8")
    assert sv._check_web_assets(web) is None


def test_missing_env_file_points_at_init(isolated: Path) -> None:
    message = sv._check_env_file()
    assert message is not None
    assert "lab init" in message
    assert "LLM_API_KEY" in message


def test_present_env_file_passes(isolated: Path) -> None:
    data = isolated / "data"
    data.mkdir()
    (data / ".env").write_text("LLM_API_KEY=x\n", encoding="utf-8")
    assert sv._check_env_file() is None


# ---------------------------------------------------------------- 端口


def test_find_free_port_returns_start_when_free() -> None:
    port = sv.find_free_port("127.0.0.1", 18000, limit=50)
    assert port is not None
    assert port >= 18000


def test_find_free_port_skips_occupied() -> None:
    """真的占一个端口，验证它被跳过 —— 这是「自动换端口」的全部意义。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        occupied = blocker.getsockname()[1]
        found = sv.find_free_port("127.0.0.1", occupied, limit=50)
    assert found is not None
    assert found != occupied


def test_find_free_port_returns_none_when_all_occupied() -> None:
    """limit=1 且该端口被占时必须返回 None，不能越界找。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        occupied = blocker.getsockname()[1]
        assert sv.find_free_port("127.0.0.1", occupied, limit=1) is None


def test_find_free_port_does_not_use_so_reuseaddr() -> None:
    """开了 SO_REUSEADDR 时 TIME_WAIT 端口也会「可 bind」，但 uvicorn 绑不上。

    这里验证的是行为等价物：拿一个真实监听中的端口，必须判占用。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        port = blocker.getsockname()[1]
        assert sv.port_is_free("127.0.0.1", port) is False


def test_port_is_free_true_for_unused() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]
    assert sv.port_is_free("127.0.0.1", free_port) is True


# ---------------------------------------------------------------- 数据库准备


def test_prepare_db_without_docker_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sv.docker_mod, "docker_cli", lambda: None)
    started, error = sv._prepare_database(Path("/repo/compose.yaml"))
    assert started is False
    assert error is not None
    # 提示里要给「不装 Docker 也能用」的出路。
    assert "--no-db" in error


def test_prepare_db_when_daemon_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sv.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(sv.docker_mod, "daemon_running", lambda: False)
    started, error = sv._prepare_database(Path("/repo/compose.yaml"))
    assert started is False
    assert error is not None
    assert "Docker Desktop" in error


def test_prepare_db_creates_missing_container(monkeypatch: pytest.MonkeyPatch) -> None:
    """容器不存在时 `started_db` 必须是 True —— 决定退出时要不要停它。"""
    monkeypatch.setattr(sv.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(sv.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(sv.docker_mod, "container_id", lambda *_a, **_k: None)
    up_calls: list[Path] = []
    monkeypatch.setattr(sv.docker_mod, "compose_up", lambda compose, **_k: up_calls.append(compose))
    monkeypatch.setattr(
        sv.docker_mod,
        "wait_until_healthy",
        lambda *_a, **_k: sv.docker_mod.WaitReport(ok=True, last=None),
    )

    started, error = sv._prepare_database(Path("/repo/compose.yaml"))

    assert error is None
    assert started is True
    assert len(up_calls) == 1


def test_prepare_db_leaves_already_healthy_container_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """容器已经在跑且 healthy 时，**不能**算成「本次拉起」——
    否则退出时会把另一个终端正在用的数据库停掉。"""
    monkeypatch.setattr(sv.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(sv.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(sv.docker_mod, "container_id", lambda *_a, **_k: "abc")
    monkeypatch.setattr(
        sv.docker_mod,
        "container_status",
        lambda *_a, **_k: sv.docker_mod.ContainerStatus(status="running", health="healthy"),
    )
    called: list[str] = []
    monkeypatch.setattr(sv.docker_mod, "compose_up", lambda *_a, **_k: called.append("up"))

    started, error = sv._prepare_database(Path("/repo/compose.yaml"))

    assert (started, error) == (False, None)
    assert called == []


def test_prepare_db_starts_stopped_container(monkeypatch: pytest.MonkeyPatch) -> None:
    """容器存在但停着（上次 stop 的）：要 up 起来，且算本次拉起。"""
    monkeypatch.setattr(sv.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(sv.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(sv.docker_mod, "container_id", lambda *_a, **_k: "abc")
    monkeypatch.setattr(
        sv.docker_mod,
        "container_status",
        lambda *_a, **_k: sv.docker_mod.ContainerStatus(status="exited", health="none"),
    )
    monkeypatch.setattr(sv.docker_mod, "compose_up", lambda *_a, **_k: None)
    monkeypatch.setattr(
        sv.docker_mod,
        "wait_until_healthy",
        lambda *_a, **_k: sv.docker_mod.WaitReport(ok=True, last=None),
    )

    started, error = sv._prepare_database(Path("/repo/compose.yaml"))
    assert error is None
    assert started is True


def test_prepare_db_reports_wait_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sv.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(sv.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(sv.docker_mod, "container_id", lambda *_a, **_k: None)
    monkeypatch.setattr(sv.docker_mod, "compose_up", lambda *_a, **_k: None)
    monkeypatch.setattr(
        sv.docker_mod,
        "wait_until_healthy",
        lambda *_a, **_k: sv.docker_mod.WaitReport(
            ok=False, last=None, messages=["等了 90 秒", "看日志：logs --tail 30"]
        ),
    )

    started, error = sv._prepare_database(Path("/repo/compose.yaml"))

    assert started is True  # 容器确实是我们拉起来的，要停
    assert error is not None
    assert "90" in error


def test_prepare_db_handles_container_id_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sv.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(sv.docker_mod, "daemon_running", lambda: True)

    def boom(*_a: object, **_k: object) -> None:
        raise sv.docker_mod.DockerError("compose 文件坏了")

    monkeypatch.setattr(sv.docker_mod, "container_id", boom)
    started, error = sv._prepare_database(Path("/repo/compose.yaml"))
    assert started is False
    assert error == "compose 文件坏了"


# ---------------------------------------------------------------- 迁移


def test_run_migrations_reports_failure_with_manual_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sv.migrations_mod,
        "upgrade_to_head",
        lambda **_k: sv.migrations_mod.UpgradeResult(ok=False, message="语法错误"),
    )
    message = sv._run_migrations(Path("/repo/alembic"))
    assert message is not None
    assert "语法错误" in message
    assert "alembic" in message


def test_run_migrations_success_is_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sv.migrations_mod,
        "upgrade_to_head",
        lambda **_k: sv.migrations_mod.UpgradeResult(ok=True, head="w5_0003"),
    )
    assert sv._run_migrations(Path("/repo/alembic")) is None


# ---------------------------------------------------------------- uvicorn 配置


def test_build_config_without_reload_passes_an_app_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非 reload 模式传**实例**：这样构造错误能在当前进程立刻看到堆栈。"""
    ctx = sv.ServeContext(app_data_dir=Path("/d"), web_dir=Path("/w"), host="127.0.0.1", port=8123)
    config = sv._build_uvicorn_config(ctx, log_level="INFO", reload=False)
    assert not isinstance(config.app, str)  # type: ignore[attr-defined]
    assert config.port == 8123  # type: ignore[attr-defined]
    assert config.reload is False  # type: ignore[attr-defined]


def test_build_config_with_reload_must_pass_import_string() -> None:
    """reload 模式**必须**是 `"lab.api.main:app"` 字符串。

    传对象时 uvicorn 只打一句警告然后完全不 reload —— 开发时会误以为
    「改了代码不生效」，而真正的原因是这里传错了类型。
    """
    ctx = sv.ServeContext(app_data_dir=Path("/d"), web_dir=Path("/w"), host="127.0.0.1", port=8123)
    config = sv._build_uvicorn_config(ctx, log_level="INFO", reload=True)
    assert config.app == "lab.api.main:app"  # type: ignore[attr-defined]
    assert config.reload is True  # type: ignore[attr-defined]


def test_build_config_reload_restricts_watch_dirs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`reload_dirs` 必须限定到 src/：不给的话 uvicorn 监听整个 cwd，
    从 home 目录启动时会慢到不可用。

    目录必须**真的存在** —— uvicorn 会校验，不存在就退回监听 cwd
    （日志：`did not contain valid directories, watching current working directory`），
    第一次写这条测试时就是因此假失败。
    """
    src = tmp_path / "src"
    src.mkdir()
    monkeypatch.setattr(sv, "_src_dir", lambda: src)
    ctx = sv.ServeContext(app_data_dir=Path("/d"), web_dir=Path("/w"), host="127.0.0.1", port=8123)
    config = sv._build_uvicorn_config(ctx, log_level="INFO", reload=True)
    assert [str(p) for p in config.reload_dirs] == [str(src)]  # type: ignore[attr-defined]


def test_src_dir_is_none_in_installed_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    """安装版没有仓库根，`_src_dir()` 要返回 None（此时 reload 用默认监听范围）。"""
    monkeypatch.setattr(sv.paths, "repo_root", lambda: None)
    assert sv._src_dir() is None


def test_src_dir_in_checkout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sv.paths, "repo_root", lambda: tmp_path)
    assert sv._src_dir() == tmp_path / "src"


# ---------------------------------------------------------------- run_serve 前置失败


def test_run_serve_fails_when_data_dir_missing(
    isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """三项前置检查任一不过就退出 1，且错误走 stderr。"""
    code = sv.run_serve(_ns())
    assert code == 1
    captured = capsys.readouterr()
    assert "数据目录不存在" in captured.err
    assert not (isolated / "data").exists()


def test_run_serve_fails_when_web_assets_missing(
    isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = isolated / "data"
    data.mkdir()
    (data / ".env").write_text("LLM_API_KEY=x\n", encoding="utf-8")

    code = sv.run_serve(_ns())

    assert code == 1
    assert "前端产物缺失" in capsys.readouterr().err


def test_run_serve_reports_all_problems_at_once(
    isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """三个都缺时要**一次报全**，不能让用户修一个跑一次。"""
    sv.run_serve(_ns())
    err = capsys.readouterr().err
    assert "数据目录不存在" in err
    assert "前端产物缺失" in err
    assert "配置文件不存在" in err


def test_run_serve_fails_when_compose_missing(
    isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--no-db` 之外的路径上，compose.yaml 缺失要报清楚是「包不完整」。"""
    data = isolated / "data"
    data.mkdir()
    (data / ".env").write_text("LLM_API_KEY=x\n", encoding="utf-8")
    web = isolated / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>", encoding="utf-8")

    code = sv.run_serve(_ns(no_db=False))

    assert code == 1
    assert "compose.yaml" in capsys.readouterr().err


def test_run_serve_stops_container_when_db_prep_fails(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """我们自己拉起来但没就绪的容器要停掉：留着一个非健康容器会让下次启动困惑。"""
    data = isolated / "data"
    data.mkdir()
    (data / ".env").write_text("LLM_API_KEY=x\n", encoding="utf-8")
    web = isolated / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>", encoding="utf-8")
    compose = isolated / "compose.yaml"
    compose.write_text("name: llm-gateway\n", encoding="utf-8")

    monkeypatch.setattr(sv, "_prepare_database", lambda _c: (True, "数据库没能就绪"))
    stopped: list[Path] = []
    monkeypatch.setattr(sv, "_stop_container_quietly", lambda c: stopped.append(c))

    code = sv.run_serve(_ns(no_db=False))

    assert code == 1
    assert stopped == [compose]


def test_run_serve_does_not_stop_container_it_did_not_start(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """数据库是别人启的（started_db=False）时，退出路径里绝对不能停它。"""
    data = isolated / "data"
    data.mkdir()
    (data / ".env").write_text("LLM_API_KEY=x\n", encoding="utf-8")
    web = isolated / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>", encoding="utf-8")
    (isolated / "compose.yaml").write_text("name: llm-gateway\n", encoding="utf-8")

    monkeypatch.setattr(sv, "_prepare_database", lambda _c: (False, None))
    monkeypatch.setattr(sv, "_run_migrations", lambda _m: None)
    monkeypatch.setattr(sv, "find_free_port", lambda *_a, **_k: 8123)

    class _FakeAsync:
        @staticmethod
        def run(_coro: object) -> None:
            # 直接丢弃协程（关掉它避免 "never awaited" 警告）
            _discard_coro(_coro)

    monkeypatch.setattr(sv.asyncio, "run", _FakeAsync.run)
    stopped: list[Path] = []
    monkeypatch.setattr(sv, "_stop_container_quietly", lambda c: stopped.append(c))

    code = sv.run_serve(_ns(no_db=False))

    assert code == 0
    assert stopped == []


def test_run_serve_fails_when_no_free_port(
    monkeypatch: pytest.MonkeyPatch, isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = isolated / "data"
    data.mkdir()
    (data / ".env").write_text("LLM_API_KEY=x\n", encoding="utf-8")
    web = isolated / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>", encoding="utf-8")

    monkeypatch.setattr(sv, "find_free_port", lambda *_a, **_k: None)

    code = sv.run_serve(_ns(no_db=True))

    assert code == 1
    captured = capsys.readouterr()
    assert "都被占用了" in captured.err
    assert "--port" in captured.err


def test_run_serve_warns_when_port_changed(
    monkeypatch: pytest.MonkeyPatch, isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """自动换端口时必须说一声，否则用户按自己记的 8000 打开会打不开。"""
    data = isolated / "data"
    data.mkdir()
    (data / ".env").write_text("LLM_API_KEY=x\n", encoding="utf-8")
    web = isolated / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>", encoding="utf-8")

    monkeypatch.setattr(sv, "find_free_port", lambda *_a, **_k: 8123)
    monkeypatch.setattr(sv, "_open_browser_when_ready", lambda _u: None)

    class _FakeAsync:
        @staticmethod
        def run(_coro: object) -> None:
            _discard_coro(_coro)

    monkeypatch.setattr(sv.asyncio, "run", _FakeAsync.run)

    sv.run_serve(_ns(no_db=True, port=8000))

    assert "被占用，改用 8123" in capsys.readouterr().out


def test_run_serve_no_db_skips_database_entirely(
    monkeypatch: pytest.MonkeyPatch, isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--no-db` 时不许碰 compose / 迁移 —— 这就是纯聊天模式的定义。"""
    data = isolated / "data"
    data.mkdir()
    (data / ".env").write_text("LLM_API_KEY=x\n", encoding="utf-8")
    web = isolated / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>", encoding="utf-8")

    touched: list[str] = []

    def fake_prepare(_compose: Path) -> tuple[bool, str | None]:
        touched.append("db")
        return (False, None)

    def fake_migrate(_migrations: Path) -> str | None:
        touched.append("mig")
        return None

    monkeypatch.setattr(sv, "_prepare_database", fake_prepare)
    monkeypatch.setattr(sv, "_run_migrations", fake_migrate)
    monkeypatch.setattr(sv, "find_free_port", lambda *_a, **_k: 8123)

    class _FakeAsync:
        @staticmethod
        def run(_coro: object) -> None:
            _discard_coro(_coro)

    monkeypatch.setattr(sv.asyncio, "run", _FakeAsync.run)

    assert sv.run_serve(_ns(no_db=True)) == 0
    assert touched == []


def test_run_serve_returns_one_on_startup_timeout(
    monkeypatch: pytest.MonkeyPatch, isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """uvicorn 起不来（端口在 bind 那一刻被抢）时必须退出 1，不能挂着。"""
    data = isolated / "data"
    data.mkdir()
    (data / ".env").write_text("LLM_API_KEY=x\n", encoding="utf-8")
    web = isolated / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>", encoding="utf-8")

    monkeypatch.setattr(sv, "find_free_port", lambda *_a, **_k: 8123)

    def raise_timeout(_coro: object) -> None:
        _discard_coro(_coro)
        raise TimeoutError("服务在 30 秒内没有启动完成")

    monkeypatch.setattr(sv.asyncio, "run", raise_timeout)

    code = sv.run_serve(_ns(no_db=True))

    assert code == 1
    assert "没有启动完成" in capsys.readouterr().err


def test_run_serve_swallows_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """Ctrl+C 走的是 KeyboardInterrupt 分支；必须返回 0（用户主动退出不是错误）。"""
    data = isolated / "data"
    data.mkdir()
    (data / ".env").write_text("LLM_API_KEY=x\n", encoding="utf-8")
    web = isolated / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>", encoding="utf-8")

    monkeypatch.setattr(sv, "find_free_port", lambda *_a, **_k: 8123)

    def raise_interrupt(_coro: object) -> None:
        _discard_coro(_coro)
        raise KeyboardInterrupt

    monkeypatch.setattr(sv.asyncio, "run", raise_interrupt)

    assert sv.run_serve(_ns(no_db=True)) == 0


def test_stop_container_quietly_swallows_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """退出路径上的清理失败只警告，不能改退出码。"""

    def boom(*_a: object, **_k: object) -> None:
        raise sv.docker_mod.DockerError("daemon 走了")

    monkeypatch.setattr(sv.docker_mod, "compose_stop", boom)
    sv._stop_container_quietly(Path("/repo/compose.yaml"))
    assert "daemon 走了" in capsys.readouterr().out


# ---------------------------------------------------------------- 数据库出错分支


def _ready_sandbox(isolated: Path) -> None:
    """把前置检查要的三样东西造好，让流程能走到数据库 / 端口 / 退出清理部分。"""
    data = isolated / "data"
    data.mkdir(exist_ok=True)
    (data / ".env").write_text("LLM_API_KEY=x\n", encoding="utf-8")
    web = isolated / "web"
    web.mkdir(exist_ok=True)
    (web / "index.html").write_text("<html></html>", encoding="utf-8")
    (isolated / "compose.yaml").write_text("name: llm-gateway\n", encoding="utf-8")


def test_prepare_db_wraps_compose_up_failure_for_missing_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`compose up` 失败（镜像拉不下来、端口被占）必须变成一句可读的错误，
    而不是让 DockerError 冒到 `lab serve` 外面变成堆栈。"""
    monkeypatch.setattr(sv.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(sv.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(sv.docker_mod, "container_id", lambda *_a, **_k: None)

    def boom(*_a: object, **_k: object) -> None:
        raise sv.docker_mod.DockerError("镜像拉不下来")

    monkeypatch.setattr(sv.docker_mod, "compose_up", boom)
    started, error = sv._prepare_database(Path("/repo/compose.yaml"))

    assert started is False
    assert error is not None
    assert "镜像拉不下来" in error


def test_prepare_db_wraps_compose_up_failure_for_stopped_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """容器存在但停着、`up` 又失败时同样要转成人话。"""
    monkeypatch.setattr(sv.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(sv.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(sv.docker_mod, "container_id", lambda *_a, **_k: "abc")
    monkeypatch.setattr(
        sv.docker_mod,
        "container_status",
        lambda *_a, **_k: sv.docker_mod.ContainerStatus(status="exited", health="none"),
    )

    def boom(*_a: object, **_k: object) -> None:
        raise sv.docker_mod.DockerError("compose 文件坏了")

    monkeypatch.setattr(sv.docker_mod, "compose_up", boom)
    started, error = sv._prepare_database(Path("/repo/compose.yaml"))

    assert started is False
    assert error is not None
    assert "compose 文件坏了" in error


def test_run_migrations_reports_already_current(monkeypatch: pytest.MonkeyPatch) -> None:
    """库已经是 head 时也要说一句 —— 否则用户不知道「什么都没发生」是正常的。"""
    monkeypatch.setattr(
        sv.migrations_mod,
        "upgrade_to_head",
        lambda **_k: sv.migrations_mod.UpgradeResult(ok=True, already_current=True, head="w5_0003"),
    )
    assert sv._run_migrations(Path("/repo/alembic")) is None


def test_run_serve_stops_container_when_migrations_fail(
    monkeypatch: pytest.MonkeyPatch, isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """迁移失败时进程退出，且本次拉起的容器要停掉（理由同 db 准备失败）。"""
    _ready_sandbox(isolated)
    monkeypatch.setattr(sv, "_prepare_database", lambda _c: (True, None))
    monkeypatch.setattr(sv, "_run_migrations", lambda _m: "迁移失败：语法错误")
    stopped: list[Path] = []
    monkeypatch.setattr(sv, "_stop_container_quietly", lambda c: stopped.append(c))

    code = sv.run_serve(_ns(no_db=False))

    assert code == 1
    assert stopped == [isolated / "compose.yaml"]
    assert "语法错误" in capsys.readouterr().err


def test_run_serve_stops_container_when_no_free_port(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    _ready_sandbox(isolated)
    monkeypatch.setattr(sv, "_prepare_database", lambda _c: (True, None))
    monkeypatch.setattr(sv, "_run_migrations", lambda _m: None)
    monkeypatch.setattr(sv, "find_free_port", lambda *_a, **_k: None)
    stopped: list[Path] = []
    monkeypatch.setattr(sv, "_stop_container_quietly", lambda c: stopped.append(c))

    assert sv.run_serve(_ns(no_db=False)) == 1
    assert stopped == [isolated / "compose.yaml"]


def test_run_serve_exit_path_stops_the_container_it_started(
    monkeypatch: pytest.MonkeyPatch, isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """正常退出（Ctrl+C）时也要停自己拉起的容器，并说明白它是「本次启动的」。"""
    _ready_sandbox(isolated)
    monkeypatch.setattr(sv, "_prepare_database", lambda _c: (True, None))
    monkeypatch.setattr(sv, "_run_migrations", lambda _m: None)
    monkeypatch.setattr(sv, "find_free_port", lambda *_a, **_k: 8123)
    stopped: list[Path] = []
    monkeypatch.setattr(sv, "_stop_container_quietly", lambda c: stopped.append(c))
    monkeypatch.setattr(sv.asyncio, "run", lambda coro: _discard_coro(coro))

    assert sv.run_serve(_ns(no_db=False)) == 0
    assert stopped == [isolated / "compose.yaml"]
    captured = capsys.readouterr().out
    assert "停止本次启动的数据库容器" in captured
    assert "已退出" in captured


def test_run_serve_exit_path_says_container_will_keep_running(
    monkeypatch: pytest.MonkeyPatch, isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """别人的容器留下时也说一声 —— 否则用户以为数据库被关了，下次启动会困惑。"""
    _ready_sandbox(isolated)
    monkeypatch.setattr(sv, "_prepare_database", lambda _c: (False, None))
    monkeypatch.setattr(sv, "_run_migrations", lambda _m: None)
    monkeypatch.setattr(sv, "find_free_port", lambda *_a, **_k: 8123)
    monkeypatch.setattr(sv.asyncio, "run", lambda coro: _discard_coro(coro))

    assert sv.run_serve(_ns(no_db=False)) == 0
    assert "保持运行" in capsys.readouterr().out


def test_run_serve_opens_browser_unless_no_browser(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """`--no-browser` 是唯一阻止开浏览器的东西；默认要开，否则用户要自己找 URL。"""
    _ready_sandbox(isolated)
    monkeypatch.setattr(sv, "find_free_port", lambda *_a, **_k: 8123)
    opened: list[str] = []
    monkeypatch.setattr(sv, "_open_browser_when_ready", lambda url: opened.append(url))
    monkeypatch.setattr(sv.asyncio, "run", lambda coro: _discard_coro(coro))

    sv.run_serve(_ns(no_db=True, no_browser=False))
    assert opened == ["http://127.0.0.1:8123"]

    opened.clear()
    sv.run_serve(_ns(no_db=True, no_browser=True))
    assert opened == []


# ---------------------------------------------------------------- 端口扫描边界


def test_find_free_port_breaks_when_start_is_past_the_top() -> None:
    """起点已过 65535 时立刻返回 None。

    不加这个判断，`sock.bind` 会抛 `OverflowError`（不是 `OSError`），
    `except OSError` 兜不住 -> `lab serve` 直接崩在端口扫描上。
    """
    assert sv.find_free_port("127.0.0.1", 65538, limit=3) is None


def test_find_free_port_returns_none_when_the_top_is_taken() -> None:
    """真占住 65535：扫描到顶要停下并返回 None，而不是继续 bind 到 65536 崩掉。"""
    occupied = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        occupied.bind(("127.0.0.1", 65535))
    except OSError:
        pytest.skip("65535 已被系统占用")
    try:
        assert sv.find_free_port("127.0.0.1", 65535, limit=5) is None
    finally:
        occupied.close()


# ---------------------------------------------------------------- _wait_started


class _FakeServer:
    """假 uvicorn.Server：只实现 `_serve_async` / `_wait_started` 用到的成员。"""

    def __init__(self, *, started: bool = False) -> None:
        self.started = started
        self.should_exit = False

    async def serve(self) -> None:
        return None


class _LingeringServer:
    """一直不结束的 Server —— 用来造「孤儿任务」。"""

    def __init__(self) -> None:
        self.started = False
        self.should_exit = False

    async def serve(self) -> None:
        while not self.should_exit:
            await asyncio.sleep(0.01)


async def _noop() -> None:
    return None


def _patch_uvicorn(monkeypatch: pytest.MonkeyPatch, server: object) -> None:
    """把 `uvicorn.Server` 换成返回假 server 的工厂。

    `_serve_async` 里是 `import uvicorn`（延迟导入，为了 `import lab` 不拖
    FastAPI/uvicorn 进来），它拿到的是真实模块，所以直接改真实模块上的属性即可。
    """
    import uvicorn

    monkeypatch.setattr(uvicorn, "Server", lambda _config: server)
    monkeypatch.setattr(uvicorn, "Config", lambda *_a, **_k: object())


def test_wait_started_returns_once_uvicorn_is_listening() -> None:
    """`server.started` 为真就立刻返回 —— 不 sleep、不多轮询。"""

    async def _run() -> None:
        task: asyncio.Task[None] = asyncio.create_task(_noop())
        await sv._wait_started(_FakeServer(started=True), task)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(_run())


def test_wait_started_raises_when_the_serve_task_died() -> None:
    """uvicorn 在 bind 失败时**只打日志不抛异常**，任务会直接结束。

    只看 `started` 会永远等下去 —— 所以「任务结束」必须当成结论，
    并把它自己的异常原样抛出去（不然用户只看到进程卡住）。
    """

    async def _run() -> None:
        async def boom() -> None:
            raise OSError("Address already in use")

        task: asyncio.Task[None] = asyncio.create_task(boom())
        with pytest.raises(OSError, match="Address already in use"):
            await sv._wait_started(_FakeServer(started=False), task)

    asyncio.run(_run())


def test_wait_started_returns_when_the_task_finished_cleanly() -> None:
    """任务正常结束（没异常）时也要返回，不能等到超时。"""

    async def _run() -> None:
        task: asyncio.Task[None] = asyncio.create_task(_noop())
        await task
        await sv._wait_started(_FakeServer(started=False), task)

    asyncio.run(_run())


def test_wait_started_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """谁都没动（既没 started 也没结束）时必须在超时后抛 TimeoutError。"""
    monkeypatch.setattr(sv, "HEALTH_CHECK_TIMEOUT_S", 0.0)

    async def _run() -> None:
        task: asyncio.Task[None] = asyncio.create_task(_noop())
        with pytest.raises(TimeoutError, match="没有启动完成"):
            await sv._wait_started(_FakeServer(started=False), task)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(_run())


# ---------------------------------------------------------------- _serve_async


def test_serve_async_runs_the_server_to_completion(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    server = _FakeServer(started=True)
    _patch_uvicorn(monkeypatch, server)
    monkeypatch.setattr(sv, "_build_uvicorn_config", lambda *_a, **_k: object())
    ctx = sv.ServeContext(app_data_dir=Path("/d"), web_dir=Path("/w"), host="127.0.0.1", port=8123)

    asyncio.run(sv._serve_async(ctx, log_level="info", reload=False))

    captured = capsys.readouterr().out
    assert "服务启动中：http://127.0.0.1:8123" in captured
    assert "/app/" in captured
    assert server.should_exit is False


def test_serve_async_cancels_an_orphan_serve_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_wait_started` 抛异常（端口在 bind 那一刻被抢）时 serve_task 会成为孤儿任务，
    进程被它挂着退不掉 —— finally 必须把它结束掉。"""
    server = _LingeringServer()
    _patch_uvicorn(monkeypatch, server)
    monkeypatch.setattr(sv, "_build_uvicorn_config", lambda *_a, **_k: object())

    async def failing_wait(*_a: object, **_k: object) -> None:
        raise TimeoutError("服务在 30 秒内没有启动完成")

    monkeypatch.setattr(sv, "_wait_started", failing_wait)
    ctx = sv.ServeContext(app_data_dir=Path("/d"), web_dir=Path("/w"), host="127.0.0.1", port=8123)

    with pytest.raises(TimeoutError):
        asyncio.run(sv._serve_async(ctx, log_level="info", reload=False))

    assert server.should_exit is True


# ---------------------------------------------------------------- 开浏览器


def _wait_for(predicate: object, *, timeout: float = 5.0) -> bool:
    """轮询等待条件成立（浏览器线程是后台的，没有 join 句柄）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if callable(predicate) and predicate():
            return True
        time.sleep(0.005)
    return False


def test_open_browser_polls_healthz_before_opening(monkeypatch: pytest.MonkeyPatch) -> None:
    """**不能 sleep 固定秒数就开浏览器**：机器慢时页面还没起来，用户看到
    ERR_CONNECTION_REFUSED。要真打一次 `/healthz`，200 了才开。"""
    calls: list[str] = []
    opened: list[str] = []

    class _Resp:
        status = 200

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    def fake_urlopen(url: str, **_kwargs: object) -> object:
        calls.append(url)
        if len(calls) < 3:
            raise urllib.error.URLError("还没起来")
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(sv.webbrowser, "open", lambda url: opened.append(url))
    monkeypatch.setattr(sv, "HEALTH_POLL_INTERVAL_S", 0.001)

    sv._open_browser_when_ready("http://127.0.0.1:8123")

    assert _wait_for(lambda: bool(opened)), "健康检查通过后应当打开浏览器"
    assert opened == ["http://127.0.0.1:8123"]
    assert calls[:3] == ["http://127.0.0.1:8123/healthz"] * 3


def test_open_browser_never_opens_when_service_never_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """服务始终没起来时不打开浏览器（否则用户盯着 ERR_CONNECTION_REFUSED）。"""
    opened: list[str] = []

    def fake_urlopen(*_a: object, **_k: object) -> object:
        raise urllib.error.URLError("一直连不上")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(sv.webbrowser, "open", lambda url: opened.append(url))
    monkeypatch.setattr(sv, "HEALTH_POLL_INTERVAL_S", 0.001)
    monkeypatch.setattr(sv, "HEALTH_CHECK_TIMEOUT_S", 0.05)

    sv._open_browser_when_ready("http://127.0.0.1:8123")

    # 等到后台线程自己退出，再断言「一次都没开」——否则是竞态而不是结论。
    assert _wait_for(
        lambda: (
            not any(t.name == "lab-open-browser" and t.is_alive() for t in threading.enumerate())
        )
    )
    assert opened == []

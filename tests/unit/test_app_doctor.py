"""W8-A3：`lab.app.doctor` 的契约。

`lab doctor` 是「用户唯一会照着做的东西」，所以它的每条检查都得钉住三件事：

1. **判据对不对**：`.env` 里 `LLM_API_KEY=""` 必须判「空」，不能因为引号非空就放行；
2. **话对不对**：每种失败都得指向用户真正要做的那一个动作（装 Docker ≠ 开 Docker）；
3. **不会半路崩**：任何一条探针抛异常都必须变成一条失败结果，报告要跑完。

第 3 条是 doctor 存在的意义 —— 一份断在中间的诊断等于没诊断。
"""

from __future__ import annotations

import argparse
import urllib.error
from pathlib import Path

import pytest

from lab.app import doctor as dr


def _env(tmp_path: Path, body: str) -> Path:
    """把 `.env` 写到 fixture 指定的位置（`app_data_dir()/.env`）。

    **必须走 `dr.paths.env_file()` 而不是自己拼 `tmp_path / ".env"`**：
    第一版就是自己拼的，于是四个用例全在测「文件不存在」，
    其中「注释掉的 key 不算」那条还因此**假绿**（它的断言本身就是 False）。
    """
    env = dr.paths.env_file()
    env.parent.mkdir(parents=True, exist_ok=True)
    env.write_text(body, encoding="utf-8")
    return env


@pytest.fixture
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """把所有路径指到 tmp_path，并且默认「一切都不存在」。"""
    data = tmp_path / "data"
    monkeypatch.setattr(dr.paths, "app_data_dir", lambda: data)
    monkeypatch.setattr(dr.paths, "env_file", lambda: data / ".env")
    monkeypatch.setattr(dr.paths, "web_assets_dir", lambda: tmp_path / "web")
    monkeypatch.setattr(dr.paths, "compose_file", lambda: tmp_path / "compose.yaml")
    monkeypatch.setattr(dr.paths, "migrations_dir", lambda: tmp_path / "alembic")
    # Docker 的默认值钉成「不可用」：开发机上 Docker Desktop 通常在跑，
    # 不钉的话「Docker 不可用 -> 跳过」那条分支在本地永远测不到，
    # 而 CI 上又没有 Docker —— 于是本地绿、CI 红（这个组合已经发生过一次）。
    # 想测 Docker 路径的用例自己 setattr 成 True。
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: None)
    monkeypatch.setattr(dr.docker_mod, "daemon_running", lambda: False)
    return tmp_path


def test_isolated_fixture_does_not_depend_on_the_host_docker(
    isolated: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """fixture 必须把 Docker 钉成「不可用」。

    这条用例本身不测业务，它守的是 fixture 的默认值。没有它的话，谁哪天
    把默认值改回「看真机」，那个「本地绿、CI 红」的坑会重新出现，
    而原因（fixture 漏 mock）和现象（一条数据库连接用例挂了）隔着两层。
    """
    assert dr.docker_mod.docker_cli() is None
    assert dr.docker_mod.daemon_running() is False


# ---------------------------------------------------------------- CheckResult / Report


def test_report_ok_ignores_non_blocking_failure() -> None:
    """端口被占不阻断：`lab serve` 会自动换端口。

    如果把它算成失败，纯聊天用户每次 doctor 都会看到「有问题」，
    于是这个命令的信用就没了。
    """
    report = dr.Report(
        [
            dr.CheckResult("数据目录", True),
            dr.CheckResult("端口", False, detail="8000 已占", blocking=False),
        ]
    )
    assert report.ok is True
    assert len(report.failed) == 1
    assert report.blocking_failures == []


def test_report_not_ok_when_blocking_failure() -> None:
    report = dr.Report([dr.CheckResult("数据目录", False)])
    assert report.ok is False
    assert len(report.blocking_failures) == 1


def test_safe_converts_exception_into_a_failed_result() -> None:
    """这条是 doctor 的护栏本身：探针炸掉不能带崩整份报告。"""

    def boom() -> dr.CheckResult:
        raise PermissionError("拒绝访问")

    result = dr._safe("某检查", boom)
    assert result.passed is False
    assert result.name == "某检查"
    assert "PermissionError" in result.detail
    assert "拒绝访问" in result.detail
    # fix 要说明「这是我们自己的 bug」，而不是让用户去猜自己的环境。
    assert "程序自身的问题" in result.fix


def test_safe_passes_through_successful_probe() -> None:
    assert dr._safe("x", lambda: dr.CheckResult("x", True, detail="ok")).passed is True


# ---------------------------------------------------------------- 数据目录


def test_data_dir_missing_points_at_init(isolated: Path) -> None:
    result = dr._check_data_dir()
    assert result.passed is False
    assert "lab init" in result.fix


def test_data_dir_present(isolated: Path) -> None:
    dr.paths.app_data_dir().mkdir(parents=True)
    assert dr._check_data_dir().passed is True


# ---------------------------------------------------------------- 配置文件


def test_env_missing(isolated: Path) -> None:
    result = dr._check_env_file()
    assert result.passed is False
    assert "lab init" in result.fix


def test_env_without_key_is_distinguished_from_empty_key(isolated: Path) -> None:
    """「没有这一行」和「有但空着」对用户是两个动作：加一行 / 填一个值。

    合并成一句「配置有问题」等于把定位工作推回给用户。
    """
    env = _env(isolated, "LLM_BASE_URL=https://x\n")
    missing = dr._check_env_file()
    env.write_text("LLM_API_KEY=\n", encoding="utf-8")
    blank = dr._check_env_file()

    assert missing.passed is False and blank.passed is False
    assert "没有 LLM_API_KEY" in missing.detail
    assert "是空的" in blank.detail


def test_env_quoted_empty_key_counts_as_empty(isolated: Path) -> None:
    """`LLM_API_KEY=""` 是 pydantic-settings 眼里的空值，doctor 必须同判。"""
    _env(isolated, 'LLM_API_KEY=""\n')
    result = dr._check_env_file()
    assert result.passed is False
    assert "是空的" in result.detail


def test_env_reports_key_length_but_not_the_key(isolated: Path) -> None:
    """doctor 的输出经常被贴进聊天窗口，绝不能把 key 本身打出来。"""
    _env(isolated, "LLM_API_KEY=sk-very-secret-value\n")
    result = dr._check_env_file()
    assert result.passed is True
    assert "20 字符" in result.detail
    assert "sk-very-secret-value" not in result.detail


def test_env_commented_key_does_not_count(isolated: Path) -> None:
    _env(isolated, "# LLM_API_KEY=sk-x\n")
    assert dr._check_env_file().passed is False


# ---------------------------------------------------------------- 前端产物


def test_web_assets_missing_explains_both_modes(isolated: Path) -> None:
    """装 wheel 的人和从源码跑的人要做的事完全不同，一条提示里都得给。"""
    result = dr._check_web_assets()
    assert result.passed is False
    assert "release 包" in result.fix
    assert "pnpm build" in result.fix


def test_web_assets_present(isolated: Path) -> None:
    web = isolated / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>", encoding="utf-8")
    assert dr._check_web_assets().passed is True


# ---------------------------------------------------------------- Docker


def test_docker_cli_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: None)
    result = dr._check_docker_cli()
    assert result.passed is False
    assert "--no-db" in result.fix


def test_docker_cli_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    assert dr._check_docker_cli().passed is True


def test_daemon_check_skips_when_cli_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    """没装 docker 时 daemon 那条要标「跳过」而不是「失败」。

    否则同一个根因报两次失败，用户会以为有两个问题要修。
    """
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: None)
    result = dr._check_docker_daemon()
    assert result.passed is True
    assert "跳过" in result.detail


def test_daemon_not_running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(dr.docker_mod, "daemon_running", lambda: False)
    result = dr._check_docker_daemon()
    assert result.passed is False
    assert "Docker Desktop" in result.fix


def test_daemon_running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(dr.docker_mod, "daemon_running", lambda: True)
    assert dr._check_docker_daemon().passed is True


def test_container_check_skipped_without_docker(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: None)
    result = dr._check_postgres_container()
    assert result.passed is True and "跳过" in result.detail


def test_container_check_reports_missing_compose(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """装了 wheel 但 compose.yaml 没跟来 —— 要说「换完整包」，而不是「跑 lab serve」。"""
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(dr.docker_mod, "daemon_running", lambda: True)
    result = dr._check_postgres_container()
    assert result.passed is False
    assert "release 包" in result.fix


def test_container_check_container_absent(monkeypatch: pytest.MonkeyPatch, isolated: Path) -> None:
    compose = isolated / "compose.yaml"
    compose.write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(dr.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(dr.docker_mod, "container_id", lambda *_a, **_k: None)

    result = dr._check_postgres_container()
    assert result.passed is False
    assert "容器不存在" in result.detail
    assert "lab serve" in result.fix


def test_container_check_unreadable_status(monkeypatch: pytest.MonkeyPatch, isolated: Path) -> None:
    compose = isolated / "compose.yaml"
    compose.write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(dr.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(dr.docker_mod, "container_id", lambda *_a, **_k: "abc")
    monkeypatch.setattr(dr.docker_mod, "container_status", lambda *_a, **_k: None)

    result = dr._check_postgres_container()
    assert result.passed is False
    assert "读不到状态" in result.detail


def test_container_check_ready_reports_state(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    compose = isolated / "compose.yaml"
    compose.write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(dr.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(dr.docker_mod, "container_id", lambda *_a, **_k: "abc")
    monkeypatch.setattr(
        dr.docker_mod,
        "container_status",
        lambda *_a, **_k: dr.docker_mod.ContainerStatus(status="running", health="healthy"),
    )

    result = dr._check_postgres_container()
    assert result.passed is True
    assert "running/healthy" in result.detail


def test_container_check_not_ready_gives_logs_command(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    compose = isolated / "compose.yaml"
    compose.write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(dr.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(dr.docker_mod, "container_id", lambda *_a, **_k: "abc")
    monkeypatch.setattr(
        dr.docker_mod,
        "container_status",
        lambda *_a, **_k: dr.docker_mod.ContainerStatus(status="running", health="starting"),
    )

    result = dr._check_postgres_container()
    assert result.passed is False
    assert "starting" in result.detail
    assert "logs --tail 30" in result.fix


# ---------------------------------------------------------------- 数据库连接 / 迁移


def test_database_connection_skipped_without_compose(isolated: Path) -> None:
    assert dr._check_database_connection().passed is True
    assert "跳过" in dr._check_database_connection().detail


def test_database_connection_reports_state_message(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    compose = isolated / "compose.yaml"
    compose.write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(dr.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(dr.docker_mod, "container_id", lambda *_a, **_k: "abc")
    monkeypatch.setattr(
        dr.migrations_mod,
        "check_state",
        lambda *_a, **_k: dr.migrations_mod.MigrationState(
            current=None, head=None, reachable=False, message="连不上数据库：OperationalError"
        ),
    )

    result = dr._check_database_connection()
    assert result.passed is False
    assert "OperationalError" in result.detail
    assert "DATABASE_URL" in result.fix


def test_migrations_missing_scripts(monkeypatch: pytest.MonkeyPatch, isolated: Path) -> None:
    monkeypatch.setattr(dr.migrations_mod, "head_revision", lambda *_a, **_k: None)
    result = dr._check_migrations()
    assert result.passed is False
    assert "读不到迁移脚本" in result.detail


def test_migrations_skip_when_db_unreachable(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """库都连不上时，「迁移版本」这条要说跳过 —— 否则又是一条连锁失败。"""
    monkeypatch.setattr(dr.migrations_mod, "head_revision", lambda *_a, **_k: "w5_0003")
    monkeypatch.setattr(
        dr.migrations_mod,
        "check_state",
        lambda *_a, **_k: dr.migrations_mod.MigrationState(
            current=None, head=None, reachable=False
        ),
    )
    result = dr._check_migrations()
    assert result.passed is True
    assert "跳过" in result.detail


def test_migrations_empty_database_is_reported(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """空库（current=None）不是「已是最新」—— 表还没建，第一个请求会 500。"""
    monkeypatch.setattr(dr.migrations_mod, "head_revision", lambda *_a, **_k: "w5_0003")
    monkeypatch.setattr(
        dr.migrations_mod,
        "check_state",
        lambda *_a, **_k: dr.migrations_mod.MigrationState(
            current=None, head="w5_0003", reachable=True
        ),
    )
    result = dr._check_migrations()
    assert result.passed is False
    assert "没有任何迁移记录" in result.detail


def test_migrations_behind_head(monkeypatch: pytest.MonkeyPatch, isolated: Path) -> None:
    monkeypatch.setattr(dr.migrations_mod, "head_revision", lambda *_a, **_k: "w5_0003")
    monkeypatch.setattr(
        dr.migrations_mod,
        "check_state",
        lambda *_a, **_k: dr.migrations_mod.MigrationState(
            current="w5_0002", head="w5_0003", reachable=True
        ),
    )
    result = dr._check_migrations()
    assert result.passed is False
    assert "w5_0002" in result.detail and "w5_0003" in result.detail


def test_migrations_up_to_date(monkeypatch: pytest.MonkeyPatch, isolated: Path) -> None:
    monkeypatch.setattr(dr.migrations_mod, "head_revision", lambda *_a, **_k: "w5_0003")
    monkeypatch.setattr(
        dr.migrations_mod,
        "check_state",
        lambda *_a, **_k: dr.migrations_mod.MigrationState(
            current="w5_0003", head="w5_0003", reachable=True
        ),
    )
    assert dr._check_migrations().passed is True


# ---------------------------------------------------------------- 上游


class _FakeResponse:
    def __init__(self, status: int = 200) -> None:
        self.status = status

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


class _FakeSettings:
    def __init__(self, key: str = "sk-test") -> None:
        self.llm_base_url = "https://api.example.com/"
        self.llm_api_key = _Secret(key)


class _Secret:
    def __init__(self, value: str) -> None:
        self._value = value

    def get_secret_value(self) -> str:
        return self._value


def _patch_settings(monkeypatch: pytest.MonkeyPatch, settings: object) -> None:
    import lab.core.config as config_mod

    monkeypatch.setattr(config_mod, "get_settings", lambda: settings)


def test_upstream_ok(monkeypatch: pytest.MonkeyPatch, isolated: Path) -> None:
    _patch_settings(monkeypatch, _FakeSettings())
    monkeypatch.setattr(dr.urllib.request, "urlopen", lambda *_a, **_k: _FakeResponse(200))
    result = dr._check_upstream()
    assert result.passed is True
    assert "HTTP 200" in result.detail


def test_upstream_strips_trailing_slash(monkeypatch: pytest.MonkeyPatch, isolated: Path) -> None:
    """`base_url` 末尾带 `/` 时不能拼成 `//models` —— 有的网关会 404。"""
    seen: list[str] = []

    def fake_urlopen(request: urllib.request.Request, **_kwargs: object) -> object:
        seen.append(request.full_url)
        return _FakeResponse(200)

    _patch_settings(monkeypatch, _FakeSettings())
    monkeypatch.setattr(dr.urllib.request, "urlopen", fake_urlopen)
    dr._check_upstream()
    assert seen == ["https://api.example.com/models"]


def test_upstream_401_means_bad_key(monkeypatch: pytest.MonkeyPatch, isolated: Path) -> None:
    """401/403 与「连不上」必须分开：一个要改 key，一个要改网络/地址。"""
    _patch_settings(monkeypatch, _FakeSettings())

    def raise_401(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.HTTPError("u", 401, "Unauthorized", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(dr.urllib.request, "urlopen", raise_401)
    result = dr._check_upstream()
    assert result.passed is False
    assert "401" in result.detail
    assert "LLM_API_KEY" in result.fix


def test_upstream_403_also_means_bad_key(monkeypatch: pytest.MonkeyPatch, isolated: Path) -> None:
    _patch_settings(monkeypatch, _FakeSettings())

    def raise_403(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.HTTPError("u", 403, "Forbidden", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(dr.urllib.request, "urlopen", raise_403)
    result = dr._check_upstream()
    assert "LLM_API_KEY" in result.fix


def test_upstream_other_http_error_points_at_base_url(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """404/500 说明地址或服务有问题，不是 key —— 提示必须不同。"""
    _patch_settings(monkeypatch, _FakeSettings())

    def raise_500(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.HTTPError("u", 500, "Server Error", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(dr.urllib.request, "urlopen", raise_500)
    result = dr._check_upstream()
    assert "LLM_BASE_URL" in result.fix
    assert "LLM_API_KEY" not in result.fix


def test_upstream_unreachable(monkeypatch: pytest.MonkeyPatch, isolated: Path) -> None:
    _patch_settings(monkeypatch, _FakeSettings())

    def raise_url_error(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.URLError("Name or service not known")

    monkeypatch.setattr(dr.urllib.request, "urlopen", raise_url_error)
    result = dr._check_upstream()
    assert result.passed is False
    assert "连不上" in result.detail
    assert "网络" in result.fix


def test_upstream_broken_settings_becomes_a_check(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """配置坏掉（比如 key 没填）本身要变成一条检查结果，而不是抛出去。"""
    import lab.core.config as config_mod

    def boom() -> object:
        raise ValueError("LLM_API_KEY 未设置")

    monkeypatch.setattr(config_mod, "get_settings", boom)
    result = dr._check_upstream()
    assert result.passed is False
    assert "读不到配置" in result.detail
    assert "LLM_API_KEY" in result.fix


# ---------------------------------------------------------------- 端口


def test_port_check_is_non_blocking(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lab.app.serve.port_is_free", lambda *_a: False)
    result = dr._check_port(8000)
    assert result.passed is False
    assert result.blocking is False
    assert "--port 8001" in result.fix


def test_port_check_free(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lab.app.serve.port_is_free", lambda *_a: True)
    assert dr._check_port(8000).passed is True


# ---------------------------------------------------------------- 并发进程数


def test_concurrency_check_passes_on_single_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """没设环境变量就是单 worker —— 这是唯一正确且默认的状态。"""
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)
    result = dr._check_concurrency()
    assert result.passed is True
    assert "单 worker" in result.detail


def test_concurrency_check_passes_when_explicitly_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """显式设成 1 不算问题：用户可能从别处继承了这个变量，写死 1 反而明确。

    `requested_worker_count()` 只在 `> 1` 时才报，所以 1 和 0 都走通过分支。
    """
    monkeypatch.setenv("WEB_CONCURRENCY", "1")
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)
    assert dr._check_concurrency().passed is True


def test_concurrency_check_treats_blank_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """空字符串等于没设。`docker compose` 里 `WEB_CONCURRENCY=` 很常见。"""
    monkeypatch.setenv("WEB_CONCURRENCY", "  ")
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)
    assert dr._check_concurrency().passed is True


def test_concurrency_check_treats_non_numeric_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """读不成整数就当没设。

    不在 doctor 里替用户报「你这个值不是数字」：那会让一项环境检查变成
    一项输入校验，而 uvicorn 自己启动时就会崩在这上面，报得更直接。
    """
    monkeypatch.setenv("WEB_CONCURRENCY", "four")
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)
    assert dr._check_concurrency().passed is True


def test_concurrency_check_flags_multiple_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    """核心用例：必须报出「审批会永远超时」这个后果，而不只是「设了 4」。"""
    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)

    result = dr._check_concurrency()

    assert result.passed is False
    # 非阻断：lab serve 已经钉住单 worker，不该拦着用户启动。
    assert result.blocking is False
    assert "4" in result.detail
    # 文案必须把后果说清楚，否则用户不知道为什么要管这一项。
    assert "审批" in result.fix
    assert "超时" in result.fix
    assert "单 worker" in result.fix


def test_concurrency_check_names_the_variable_that_is_actually_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """用户设的是 UVICORN_WORKERS 就别在提示里说 WEB_CONCURRENCY。

    说错变量名比不说更糟：用户会去改一个自己从来没设过的变量，改完发现没变化。
    """
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.setenv("UVICORN_WORKERS", "8")

    result = dr._check_concurrency()

    assert result.passed is False
    assert "UVICORN_WORKERS" in result.fix
    assert "8" in result.detail


def test_concurrency_check_rejects_lab_serve_multiprocess_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """这条检查非阻断的前提是 `lab serve` 真的钉住了单 worker。

    一旦有人把 `serve.py` 里的 `workers=1` 去掉，这项检查就从「提醒」
    变成「必须拦住」—— 那时 blocking 该改成 True。这条测试钉住这个前提：
    `_build_uvicorn_config` 必须显式传 workers。

    **只断言 `workers`，不断言 `use_subprocess`**：后者的定义是
    `reload or workers > 1`，reload 模式下本来就该是 True（reloader 要起
    子进程），把它一起断言会把一条正确的配置测成失败。
    """
    from pathlib import Path

    from lab.app import serve as sv

    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    ctx = sv.ServeContext(app_data_dir=Path("/d"), web_dir=Path("/w"), host="127.0.0.1", port=8123)
    # 不给 reload_dirs 制造副作用：_src_dir 在安装版返回 None，这里直接抹平。
    monkeypatch.setattr(sv, "_src_dir", lambda: None)

    for reload in (False, True):
        config = sv._build_uvicorn_config(ctx, log_level="INFO", reload=reload)
        assert config.workers == 1  # type: ignore[attr-defined]


# ---------------------------------------------------------------- _collect / run_doctor


def test_collect_runs_all_checks_in_order(monkeypatch: pytest.MonkeyPatch, isolated: Path) -> None:
    """**必须跑完所有检查**：用户想知道「一共有几个问题」，
    而不是修一个、再跑一次、发现还有第二个。"""
    names: list[str] = [
        "_check_data_dir",
        "_check_env_file",
        "_check_web_assets",
        "_check_docker_cli",
        "_check_docker_daemon",
        "_check_postgres_container",
        "_check_database_connection",
        "_check_migrations",
        "_check_upstream",
        "_check_mcp_servers",
        "_check_concurrency",
    ]
    for name in names:
        monkeypatch.setattr(dr, name, lambda _n=name: dr.CheckResult(_n, True))
    monkeypatch.setattr(dr, "_check_port", lambda p: dr.CheckResult("端口", True))

    report = dr._collect(8000)
    assert len(report.results) == 12


def test_collect_survives_a_probe_that_raises(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """一条探针炸掉时，后面的检查仍然要跑 —— 否则报告的价值（完整）就没了。"""

    def boom() -> dr.CheckResult:
        raise RuntimeError("探针炸了")

    monkeypatch.setattr(dr, "_check_data_dir", boom)
    for name in ("_check_env_file", "_check_web_assets", "_check_docker_cli"):
        monkeypatch.setattr(dr, name, lambda: dr.CheckResult("ok", True))

    report = dr._collect(8000)
    assert len(report.results) == 12
    assert any("探针炸了" in r.detail for r in report.results)


def test_run_doctor_returns_zero_when_all_pass(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        dr, "_collect", lambda _p: dr.Report([dr.CheckResult("数据目录", True, detail="/x")])
    )
    code = dr.run_doctor(_ns(port=8000))
    assert code == 0
    captured = capsys.readouterr().out
    assert "环境诊断" in captured
    assert "全部通过" in captured


def test_run_doctor_returns_one_on_blocking_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        dr,
        "_collect",
        lambda _p: dr.Report(
            [
                dr.CheckResult("数据目录", False, detail="不存在", fix="lab init"),
                dr.CheckResult("端口", False, blocking=False),
            ]
        ),
    )
    code = dr.run_doctor(_ns(port=8000))
    assert code == 1
    captured = capsys.readouterr().out
    # 阻断项用 ✗，非阻断用 !，两者不能混。
    assert dr.out.MARK_FAIL in captured
    assert dr.out.MARK_WARN in captured
    assert "1 项需要处理" in captured


def test_run_doctor_ok_with_only_warnings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        dr,
        "_collect",
        lambda _p: dr.Report(
            [dr.CheckResult("数据目录", True), dr.CheckResult("端口", False, blocking=False)]
        ),
    )
    code = dr.run_doctor(_ns(port=8000))
    assert code == 0
    assert "核心功能可用" in capsys.readouterr().out


def test_print_report_shows_fix_lines_indented(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """修法要缩进显示（从属于上面那条失败），否则用户会以为是另一条检查。"""
    report = dr.Report([dr.CheckResult("数据目录", False, detail="不存在", fix="第一行\n第二行")])
    dr._print_report(report)
    out = capsys.readouterr().out
    assert "第一行" in out and "第二行" in out
    assert "      第二行" in out


def _ns(*, port: int) -> argparse.Namespace:
    return argparse.Namespace(port=port)


def test_read_env_value_returns_none_on_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`.env` 存在但读不了（权限、被占用）时返回 None 而不是抛。

    `lab doctor` 要把问题**报出来**，一个读不了的文件不能让它整份报告崩掉。
    """
    env = tmp_path / ".env"
    env.write_text("LLM_API_KEY=x\n", encoding="utf-8")

    def deny(self: Path, **_kwargs: object) -> str:
        raise PermissionError("拒绝访问")

    monkeypatch.setattr(Path, "read_text", deny)
    assert dr._read_env_value(env, "LLM_API_KEY") is None


def test_database_connection_is_skipped_without_a_container(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """容器还没创建时不能报「连不上」—— 那是 `lab serve` 的正常起点。

    报成失败会让用户以为数据库坏了，实际只是还没启动过。
    """
    (isolated / "compose.yaml").write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(dr.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(dr.docker_mod, "container_id", lambda *_a, **_k: None)

    result = dr._check_database_connection()

    assert result.passed is True
    assert "跳过" in result.detail


def test_database_connection_ok_when_state_reachable(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    (isolated / "compose.yaml").write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(dr.docker_mod, "daemon_running", lambda: True)
    monkeypatch.setattr(dr.docker_mod, "container_id", lambda *_a, **_k: "abc")
    monkeypatch.setattr(
        dr.migrations_mod,
        "check_state",
        lambda *_a, **_k: dr.migrations_mod.MigrationState(
            current="w5_0003", head="w5_0003", reachable=True
        ),
    )

    result = dr._check_database_connection()

    assert result.passed is True
    assert "SELECT 1" in result.detail


def test_print_report_shows_fix_for_non_blocking_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """非阻断项（端口被占）也要给出修法 —— 只标个 `!` 用户不知道该干什么。"""
    report = dr.Report(
        [
            dr.CheckResult("数据目录", True),
            dr.CheckResult(
                "端口 8000",
                False,
                detail="被占用",
                fix="换端口：lab serve --port 18000",
                blocking=False,
            ),
        ]
    )
    dr._print_report(report)
    captured = capsys.readouterr().out
    assert "换端口" in captured


def test_database_connection_is_skipped_when_docker_is_down(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """Docker 不可用时「数据库连接」要跳过，不能报成第二处故障。

    错的形态（实测抓到）：`daemon_running()` 为 False 时 `container_id()`
    抛 `DockerError`，被 `_safe` 兜成
    「检查时出错：DockerError: 读取 postgres 容器状态失败…这是程序自身的问题」，
    并作为**阻断项**计入结论 —— 于是 `lab doctor` 说「2 项需要处理」，
    而根因只有一个（Docker 没开）。用户会去查那个根本不存在的程序 bug。
    """
    (isolated / "compose.yaml").write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(dr.docker_mod, "docker_cli", lambda: "/usr/bin/docker")
    monkeypatch.setattr(dr.docker_mod, "daemon_running", lambda **_k: False)

    def forbid(*_a: object, **_k: object) -> None:
        raise AssertionError("Docker 不可用时不该再去问容器")

    monkeypatch.setattr(dr.docker_mod, "container_id", forbid)

    result = dr._check_database_connection()

    assert result.passed is True
    assert "跳过" in result.detail
    assert "Docker" in result.detail


def test_collect_names_checks_with_human_readable_labels(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """探针抛异常时报出来的名字必须是人话，不能是内部函数名。

    错的形态：`_safe(getattr(check, "__name__", ...), check)` 拿到的名字是
    `_check_database_connection`，用户看到
    「✗ _check_database_connection：…」—— 既看不懂也没法搜。
    """
    (isolated / "compose.yaml").write_text("name: llm-gateway\n", encoding="utf-8")
    monkeypatch.setattr(dr, "_check_upstream", lambda: (_ for _ in ()).throw(RuntimeError("boom")))

    report = dr._collect(port=8000)

    broken = [r for r in report.results if not r.passed and "boom" in r.detail]
    assert len(broken) == 1
    assert broken[0].name == "LLM 上游"
    assert broken[0].name.startswith("_") is False


def test_upstream_is_skipped_when_the_key_is_blank(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """key 还没填时不要打网络 —— 一定是 401，前一项已经说清楚了。

    错的形态（实测抓到）：`.env` 里 `LLM_API_KEY=` 空着时，报告先给
    「✗ 配置文件：LLM_API_KEY 是空的」，紧接着又给
    「✗ LLM 上游：返回 401」，结论写「2 项需要处理」。而根因只有一个。
    用户会去查那个已经修好的第一项为什么没生效。
    """
    (isolated / ".env").write_text("LLM_API_KEY=\n", encoding="utf-8")
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    def forbid(*_a: object, **_k: object) -> None:
        raise AssertionError("key 没填时不该打网络")

    monkeypatch.setattr(dr.urllib.request, "urlopen", forbid)

    result = dr._check_upstream()

    assert result.passed is True
    assert "跳过" in result.detail
    assert "LLM_API_KEY" in result.detail


def test_upstream_still_checks_when_the_key_comes_from_the_shell(
    monkeypatch: pytest.MonkeyPatch, isolated: Path
) -> None:
    """key 从真实环境变量给的时候不能跳过 —— 那是最常见的用法。

    只看 `.env` 的话，`LLM_API_KEY=sk-... lab doctor` 会被误判成「还没填」，
    于是上游检查静默消失，key 错了也发现不了。
    """
    (isolated / ".env").write_text("LLM_API_KEY=\n", encoding="utf-8")
    monkeypatch.setenv("LLM_API_KEY", "sk-from-shell")
    _patch_settings(monkeypatch, _FakeSettings())
    monkeypatch.setattr(dr.urllib.request, "urlopen", lambda *_a, **_k: _FakeResponse(200))

    result = dr._check_upstream()

    assert result.passed is True
    assert "跳过" not in result.detail


# ----------------------------------------------------------------- MCP 服务器
def _diagnostic(
    server_id: str,
    *,
    connected: bool = True,
    tools: int = 1,
    error: str = "",
    detail: str = "",
    label: str = "",
) -> object:
    from lab.mcp.manager import ServerDiagnostic

    return ServerDiagnostic(
        server_id=server_id,
        label=label or server_id,
        connected=connected,
        tool_count=tools if connected else 0,
        error=error,
        detail=detail,
    )


def _fake_mcp(
    monkeypatch: pytest.MonkeyPatch,
    *,
    configs: list[object],
    diagnostics: list[object],
    problems: list[str] | None = None,
) -> list[str]:
    """把 MCP 的配置层与连接层都换成替身，记下 start/stop 的调用顺序。"""
    from lab.mcp import config as mcp_config
    from lab.mcp import manager as mcp_manager

    calls: list[str] = []
    monkeypatch.setattr(
        mcp_config,
        "load_with_problems",
        lambda: (configs, list(problems or [])),
    )
    monkeypatch.setattr(mcp_config, "servers_path", lambda: Path("/tmp/mcp-servers.json"))

    class _FakeManager:
        def __init__(self, given: object) -> None:
            calls.append("init")

        async def start(self) -> None:
            calls.append("start")

        async def stop(self) -> None:
            calls.append("stop")

        def diagnostics(self) -> list[object]:
            return list(diagnostics)

    monkeypatch.setattr(mcp_manager, "build_manager", _FakeManager)
    return calls


def test_mcp_without_any_config_is_not_a_problem(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没配 MCP 服务器是正常状态，不该报红。

    B1 之前所有用户都是这个状态 —— 加一条检查不能把老用户全变成"诊断失败"。
    """
    from lab.mcp import config as mcp_config

    monkeypatch.setattr(mcp_config, "load_with_problems", lambda: ([], []))
    result = dr._check_mcp_servers()
    assert result.passed is True
    assert result.blocking is True  # 通过项 blocking 无意义，保持默认
    assert "没有配置" in result.detail


def test_mcp_config_file_errors_are_reported_with_the_file_path(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """配置文件本身写坏了，要说清是哪一行、文件在哪。"""
    monkeypatch.setattr("lab.mcp.config.load_with_problems", lambda: ([], ["第 2 台超时越界"]))
    monkeypatch.setattr("lab.mcp.config.servers_path", lambda: Path("/tmp/mcp.json"))
    result = dr._check_mcp_servers()
    assert result.passed is False
    assert "1 处问题" in result.detail
    assert "/tmp/mcp.json" in result.fix
    assert "第 2 台超时越界" in result.fix


def test_mcp_single_healthy_server_says_how_many_tools(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一台时不能说「1 台都连上了」—— 那是病句。"""
    _fake_mcp(
        monkeypatch,
        configs=[object()],
        diagnostics=[_diagnostic("exa", tools=4)],
    )
    result = dr._check_mcp_servers()
    assert result.passed is True
    assert result.detail == "已连上，共 4 个工具"


def test_mcp_several_healthy_servers_aggregate_tool_counts(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_mcp(
        monkeypatch,
        configs=[object(), object()],
        diagnostics=[_diagnostic("a", tools=3), _diagnostic("b", tools=5)],
    )
    result = dr._check_mcp_servers()
    assert result.passed is True
    assert "2 台全部连上" in result.detail
    assert "8 个工具" in result.detail


def test_mcp_all_servers_down_blocks_and_lists_each_one(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """全挂是阻断项：用户的工具全废了，必须停下来让他修。"""
    _fake_mcp(
        monkeypatch,
        configs=[object(), object()],
        diagnostics=[
            _diagnostic("a", connected=False, error="a 连接失败：FileNotFoundError"),
            _diagnostic(
                "b",
                connected=False,
                error="b 连接失败：McpError: Connection closed",
                detail="服务器输出：\n  Error: cannot install package",
                label="第二台",
            ),
        ],
    )
    result = dr._check_mcp_servers()
    assert result.passed is False
    assert result.blocking is True
    assert "2 台都连不上" in result.detail
    assert "FileNotFoundError" in result.fix
    assert "cannot install package" in result.fix
    assert "enabled=false" in result.fix  # 给出"暂时关掉"的出路


def test_mcp_partial_failure_is_a_warning_with_details(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """部分失败是最常见的情形，必须能看出是哪台、为什么。

    第一版把这一支标成 `passed=True`，于是 `_print_report` 不会打印 fix 明细，
    用户只看到「1/3 台可用」—— 哪台坏了、为什么坏，一个字都没有。
    现在必须是 `passed=False, blocking=False`（走「!」那一支）。
    """
    _fake_mcp(
        monkeypatch,
        configs=[object() for _ in range(3)],
        diagnostics=[
            _diagnostic("fs", tools=16),
            _diagnostic("broken", connected=False, error="broken 连接失败：FileNotFoundError"),
            _diagnostic("slow", connected=False, error="slow 连接失败：McpError: 已关闭"),
        ],
    )
    result = dr._check_mcp_servers()
    assert result.passed is False
    assert result.blocking is False
    assert "1/3 台可用" in result.detail
    assert "FileNotFoundError" in result.fix
    assert "其余服务器不受影响" in result.fix


def test_mcp_partial_failure_does_not_fail_the_whole_report(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一台搜索服务器挂了，不该让 `lab doctor` 退出码变 1。

    否则 `lab doctor && lab serve` 这种脚本写法会在地雷上停住，
    而应用其实完全能用。
    """
    _fake_mcp(
        monkeypatch,
        configs=[object(), object()],
        diagnostics=[
            _diagnostic("fs", tools=16),
            _diagnostic("broken", connected=False, error="broken 连接失败：boom"),
        ],
    )
    report = dr.Report(results=[dr._check_mcp_servers()])
    assert report.ok is True


def test_mcp_probe_always_stops_the_connections(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """连完必须关。

    真机上每台服务器都是一个 node 子进程，doctor 连完不关会留下孤儿进程 ——
    而 doctor 恰恰是用户"感觉不对劲就来跑一下"的命令，跑几次就攒一堆。
    """
    calls = _fake_mcp(monkeypatch, configs=[object()], diagnostics=[_diagnostic("a")])
    dr._check_mcp_servers()
    assert calls == ["init", "start", "stop"]


def test_mcp_manager_crash_becomes_one_failed_check(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """连接层整个炸了，也只能变成一条失败结果，不能让 doctor 断在中途。"""
    monkeypatch.setattr("lab.mcp.config.load_with_problems", lambda: ([object()], []))
    monkeypatch.setattr("lab.mcp.config.servers_path", lambda: Path("/tmp/mcp.json"))

    def _boom(given: object) -> object:
        raise RuntimeError("忘了装 npx")

    monkeypatch.setattr("lab.mcp.manager.build_manager", _boom)
    report = dr.Report(results=[dr._safe("MCP 服务器", dr._check_mcp_servers)])
    assert len(report.results) == 1
    assert report.results[0].name == "MCP 服务器"
    assert report.results[0].passed is False
    assert "RuntimeError" in report.results[0].detail


def test_mcp_check_is_registered_in_collect(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """光有函数不算接上：`_collect` 的列表里得有它。"""
    from lab.mcp import config as mcp_config

    monkeypatch.setattr(mcp_config, "load_with_problems", lambda: ([], []))
    report = dr._collect(port=8000)
    names = [item.name for item in report.results]
    assert "MCP 服务器" in names
    # 顺序：MCP 在「LLM 上游」之后、「端口」之前 —— 都是外部依赖，
    # 但 MCP 是本机的，放在端口这种纯本地检查前面。
    assert names.index("LLM 上游") < names.index("MCP 服务器") < names.index("端口")


def test_concurrency_check_is_registered_in_collect(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """光有函数不算接上：`_collect` 的列表里得有它。

    位置钉在「MCP 服务器」之后、「端口」之前：并发进程数是纯本地判断，
    能立刻知道；端口要真去 bind 一下。把本地项排在探测项前面，用户的读法
    是「先看有没有配错，再看环境顺不顺」。
    """
    from lab.mcp import config as mcp_config

    monkeypatch.setattr(mcp_config, "load_with_problems", lambda: ([], []))
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)

    report = dr._collect(port=8000)
    names = [item.name for item in report.results]

    assert "并发进程数" in names
    assert names.index("MCP 服务器") < names.index("并发进程数") < names.index("端口")
    # 端口的每一项都带具体端口号，用名字区分；这条也顺带确认端口仍是最后一项。
    assert names[-1] == "端口"

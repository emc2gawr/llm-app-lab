"""W8-A1：`lab.paths` 的三级路径回退，以及它守住的那些「静默失效」。

这个文件测的不是「函数返回了个 Path」，而是**装作装进 site-packages 之后，
路径还会不会指到用户以为的地方**。为什么值得单独一个文件：

1. `parents[3]` 这类锚点在 editable 安装下永远是对的，于是整个开发期都发现不了
   问题；错误只在「用户装完 wheel 第一次运行」时暴露，而且不抛异常 ——
   用户看到的是「我配的 provider 没了」，接口还在返回 200。
2. 三个分支（检出 / 安装 / 显式覆盖）里有两条在开发机上走不到，
   不写测试就等于没写过。

`repo_root()` 被 monkeypatch 成 `None` 来模拟「装进 site-packages」，
这是这里唯一能表达「不再是检出」的手段。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from lab import paths
from lab.core.config import Settings


# ---------------------------------------------------------------- 1) 仓库检出
def test_repo_root_is_detected_in_a_checkout() -> None:
    """本仓库就是检出，`repo_root()` 必须认出根（判据是 pyproject.toml）。"""
    root = paths.repo_root()
    assert root is not None
    assert (root / "pyproject.toml").is_file()
    assert (root / "src" / "lab").is_dir()


def test_data_dir_in_a_checkout_stays_inside_the_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    """检出里 `data/` 必须还是仓库的 `data/` —— 这是 21 份文档和 1 个 provider 的家。

    改成平台目录会**静默丢数据**：老文件还在仓库里，但新代码去平台目录读，
    读不到就当没有，接口照常 200。
    """
    monkeypatch.setenv(paths.DATA_DIR_ENV, "")
    root = paths.repo_root()
    assert root is not None
    assert paths.app_data_dir() == root / "data"


def test_web_dist_in_a_checkout_uses_web_dist_under_repo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """检出里必须用 `web/dist`（vite 产物），不能用包内快照。

    若让包内 `lab/web_dist/` 盖住它，开发机上会出现「改了前端、重新 build，
    页面还是旧的」—— 和容器里 `/app/` 那个坑同类。
    """
    monkeypatch.setenv(paths.DATA_DIR_ENV, "")
    root = paths.repo_root()
    assert root is not None
    assert paths.web_assets_dir() == root / "web" / "dist"


def test_env_file_in_a_checkout_is_repo_root_dot_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(paths.ENV_FILE_ENV, raising=False)
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)
    root = paths.repo_root()
    assert root is not None
    assert paths.env_file() == root / ".env"


def test_env_file_follows_lab_data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`LAB_DATA_DIR` 设了之后 `.env` 必须跟着走 —— 否则 `--data-dir` 是半个开关。

    错的形态：`lab init --data-dir D:\\lab` 把 `uploads/` 建到 `D:\\lab`，
    `.env` 却留在仓库根。用户以为应用整个搬过去了，实际只搬了一半；
    删掉仓库（或换台机器只拷数据目录）之后配置就没了，而且**没有任何报错**。
    文档 5.1 和第 835 行的验收项都点名要求这个行为。
    """
    monkeypatch.delenv(paths.ENV_FILE_ENV, raising=False)
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "labdata"))
    assert paths.env_file() == tmp_path / "labdata" / ".env"


def test_env_file_does_not_depend_on_which_file_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """判据必须是「环境变量设没设」，不能是「数据目录里有没有 .env」。

    用后者的话，`lab init --data-dir 全新目录` 会因为那里还没有 `.env`
    而回退到仓库根，于是 init 报「已存在，跳过」—— 新配置永远建不出来。
    """
    monkeypatch.delenv(paths.ENV_FILE_ENV, raising=False)
    data = tmp_path / "labdata"
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(data))

    # 数据目录不存在时也只能指向它，不能回退仓库根。
    assert paths.env_file() == data / ".env"

    data.mkdir()
    (data / ".env").write_text("LAB_TEST=1\n", encoding="utf-8")
    assert paths.env_file() == data / ".env"


# ---------------------------------------------------------------- 2) 显式覆盖
def test_data_dir_env_var_wins_over_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`LAB_DATA_DIR` 优先级最高：容器和「把数据放 D 盘」都靠它。"""
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "custom"))
    assert paths.app_data_dir() == tmp_path / "custom"


def test_data_dir_env_var_expands_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """`LAB_DATA_DIR=~/lab-data` 要展开，不能留一个字面 `~` 目录名。"""
    monkeypatch.setenv(paths.DATA_DIR_ENV, "~/lab-data")
    got = paths.app_data_dir()
    assert "~" not in str(got)
    assert got == Path.home() / "lab-data"


def test_blank_env_var_is_treated_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """`LAB_DATA_DIR=`（空串）要当没设，和 `WEB_DIST` 留空同一个约定。

    不这么处理的话，导出脚本里那句 `export LAB_DATA_DIR=` 会让数据目录变成
    当前工作目录，`providers.json` 就出现在「用户跑到哪就跟到哪」的地方。
    """
    monkeypatch.setenv(paths.DATA_DIR_ENV, "   ")
    root = paths.repo_root()
    assert root is not None
    assert paths.app_data_dir() == root / "data"


def test_env_file_env_var_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(paths.ENV_FILE_ENV, str(tmp_path / "special.env"))
    assert paths.env_file() == tmp_path / "special.env"


# ---------------------------------------------------------------- 3) 安装版
def test_installed_layout_falls_back_to_platform_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """不是检出（wheel 装进 site-packages）时走平台目录，而不是 venv 里的鬼路径。"""
    monkeypatch.setattr(paths, "repo_root", lambda: None)
    monkeypatch.setenv(paths.DATA_DIR_ENV, "")
    monkeypatch.setattr(paths, "platform_data_dir", lambda: tmp_path / "platform")
    assert paths.app_data_dir() == tmp_path / "platform"


def test_installed_layout_uses_bundled_web_assets(monkeypatch: pytest.MonkeyPatch) -> None:
    """安装版的前端在包里（`lab/web_dist`，A2 拷进来的），不在 `web/dist`。

    `web/dist` 是 gitignore 的构建产物，wheel 里根本没有 —— 如果这里还指它，
    装完的用户永远打不开 `/app/`（而且是没有报错的 404）。
    """
    monkeypatch.setattr(paths, "repo_root", lambda: None)
    got = paths.web_assets_dir()
    assert got == Path(paths.__file__).resolve().parent / paths.WEB_ASSETS_DIRNAME
    assert got.name == "web_dist"


def test_checkout_console_assets_dir_is_web_dist_console(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """检出版走 `web/dist-console`：`vite.console.config.ts` 的 outDir。

    这里同时断言它和 `web_assets_dir()` **不是同一个目录** —— 两个前端是两份独立
    产物，复制粘贴时最容易犯的错就是把 `dist` 写成同一处。
    """
    monkeypatch.setattr(paths, "repo_root", lambda: tmp_path)
    got = paths.console_assets_dir()
    assert got == tmp_path / "web" / "dist-console"
    assert got != paths.web_assets_dir()


def test_installed_layout_uses_bundled_console_assets(monkeypatch: pytest.MonkeyPatch) -> None:
    """安装版的控制台产物在包里（`lab/web_dist_console`），不在 `web/dist-console`。"""
    monkeypatch.setattr(paths, "repo_root", lambda: None)
    got = paths.console_assets_dir()
    assert got == Path(paths.__file__).resolve().parent / paths.CONSOLE_ASSETS_DIRNAME
    assert got.name == "web_dist_console"


def test_installed_layout_puts_env_file_in_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """安装版的 `.env` 只能放数据目录：仓库根在 site-packages 里不存在。"""
    monkeypatch.setattr(paths, "repo_root", lambda: None)
    monkeypatch.delenv(paths.ENV_FILE_ENV, raising=False)
    # 必须清掉 LAB_DATA_DIR：它优先级更高，留着的话 env_file() 会走数据目录，
    # 这条用例就变成在测「外部有没有设这个变量」，而不是「安装版的 .env 落在哪」。
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)
    monkeypatch.setattr(paths, "platform_data_dir", lambda: tmp_path / "platform")
    assert paths.env_file() == tmp_path / "platform" / ".env"


# ------------------------------------------------------- 4) 平台目录三个分支
def test_platform_data_dir_windows_prefers_localappdata() -> None:
    environ = {
        "LOCALAPPDATA": r"C:\Users\u\AppData\Local",
        "APPDATA": r"C:\Users\u\AppData\Roaming",
    }
    got = paths._platform_data_dir("win32", environ, Path("/home/u"))
    assert got == Path(r"C:\Users\u\AppData\Local") / paths.APP_DIR_NAME


def test_platform_data_dir_windows_falls_back_to_appdata() -> None:
    """没有 LOCALAPPDATA 时退到 APPDATA：漫游目录也比 `~` 好，至少还是用户目录。"""
    environ = {"APPDATA": r"C:\Users\u\AppData\Roaming"}
    got = paths._platform_data_dir("win32", environ, Path("/home/u"))
    assert got == Path(r"C:\Users\u\AppData\Roaming") / paths.APP_DIR_NAME


def test_platform_data_dir_windows_falls_back_to_home() -> None:
    """两个环境变量都没有（服务账号 / 精简环境）也要给出一个确定路径。"""
    got = paths._platform_data_dir("win32", {}, Path(r"C:\Users\u"))
    assert got == Path(r"C:\Users\u") / "AppData" / "Local" / paths.APP_DIR_NAME


def test_platform_data_dir_macos_uses_application_support() -> None:
    """macOS 用 `~/Library/Application Support`，不是 `~/.local/share`。"""
    got = paths._platform_data_dir("darwin", {}, Path("/Users/u"))
    assert got == Path("/Users/u") / "Library" / "Application Support" / paths.APP_DIR_NAME


def test_platform_data_dir_linux_prefers_xdg() -> None:
    got = paths._platform_data_dir("linux", {"XDG_DATA_HOME": "/xdg/data"}, Path("/home/u"))
    assert got == Path("/xdg/data") / paths.APP_DIR_NAME


def test_platform_data_dir_linux_empty_xdg_falls_back() -> None:
    """`XDG_DATA_HOME=`（空串）按未设处理，回 `~/.local/share`。"""
    got = paths._platform_data_dir("linux", {"XDG_DATA_HOME": ""}, Path("/home/u"))
    assert got == Path("/home/u") / ".local" / "share" / paths.APP_DIR_NAME


def test_platform_data_dir_wrapper_matches_current_platform() -> None:
    """`platform_data_dir()` 是薄包装，但它是**真正被调用的那个**（其余用例都
    monkeypatch 掉它来模拟安装版）。所以这里必须实打实地跑一次，否则
    「包装有没有把 `sys.platform` / `os.environ` 传对」永远没人验。
    """
    expected = paths._platform_data_dir(sys.platform, os.environ, Path.home())
    assert paths.platform_data_dir() == expected
    assert paths.platform_data_dir().name == paths.APP_DIR_NAME


def test_platform_data_dir_never_creates_anything(tmp_path: Path) -> None:
    """只算路径，不建目录。

    `config.py` 在 class body 里就调 `env_file()`，而 `env_file()` 会走到
    `app_data_dir()`；如果导入期建目录，那么 `--help`、`alembic heads`
    这些只想打印帮助的命令也会去动用户磁盘。
    """
    probe = tmp_path / "should-not-exist"
    got = paths._platform_data_dir("linux", {"XDG_DATA_HOME": str(probe)}, Path.home())
    assert got == probe / paths.APP_DIR_NAME
    assert not probe.exists()


# ------------------------------------------------ 5) LAB_DATA_DIR 写进 .env 的守卫
def _settings(**overrides: object) -> Settings:
    """构造不读 `.env` 的 Settings（和 `test_config_w4.py` 同一套手法）。"""
    return Settings.model_validate({"_env_file": None, **overrides})


def test_lab_data_dir_from_env_var_is_accepted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """真实环境变量设置的 `LAB_DATA_DIR` 与 `app_data_dir()` 一致，不报错。"""
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "custom"))
    settings = _settings(LAB_DATA_DIR=str(tmp_path / "custom"))
    assert settings.lab_data_dir == tmp_path / "custom"


def test_lab_data_dir_in_dotenv_raises_instead_of_silently_ignored(tmp_path: Path) -> None:
    """写在 `.env` 里的 `LAB_DATA_DIR` 必须**报错**，不能沉默地不生效。

    这是本模块存在的最实际的理由：`Settings` 能从 `.env` 读到它，
    而 `app_data_dir()` 读不到（`paths` 不能反向 import `config`，否则成环）。
    两者不一致的表现是「配置里明明写了新目录，数据还是落在老地方」，
    看起来一切正常。宁可启动就炸。

    这里没有设置环境变量，所以 `app_data_dir()` 返回仓库 `data/`，
    与传入的 `tmp_path` 不同 —— 正是要抓的那种不一致。
    """
    from pydantic import ValidationError

    with pytest.raises(ValidationError) as exc_info:
        _settings(LAB_DATA_DIR=str(tmp_path / "declared-only-in-env-file"))
    assert "没有生效" in str(exc_info.value)


def test_empty_path_fields_normalize_to_none() -> None:
    """`.env` 里写 `WEB_DIST=` / `LAB_DATA_DIR=` 要给 `None`，不能给 `Path(".")`。

    这是 A1 实现过程中实测出来的真 bug：pydantic 把空字符串转成 `Path(".")`
    （当前工作目录），而 `Path(".").is_dir()` 是 **True** —— 于是「没配」
    被当成「配了」，`/app/` 挂到 cwd 上、数据写进「用户当时所在的目录」。
    """
    settings = _settings(WEB_DIST="", LAB_DATA_DIR="")
    assert settings.web_dist is None
    assert settings.lab_data_dir is None


# ---------------------------------------------------------------- 6) 打包产物契约
def test_bundled_assets_are_served_from_app_base() -> None:
    """包内前端产物的资源路径必须是 `/app/` 开头，否则装完是白屏。

    这条用例平时会 skip：`src/lab/web_dist/` 是 `scripts/build_wheel.sh` 生成的
    gitignore 产物，干净 clone 和 CI 里都没有。但只要有人跑过打包脚本，
    它就生效 —— 用来拦「前端是用默认 base 构建的」这个错误。

    为什么这个错误值得专门一条用例：默认 `vite build` 产出 `/assets/index-xxx.js`，
    而 `index.html` 被挂在 `/app/` 下，浏览器会去 `http://host/assets/...` 找文件
    → 404 → **整页白屏**。后端日志里 `/app/` 是 200、`/healthz` 是 200，
    看起来一切正常，只有页面是白的。构建脚本里已经设了 `VITE_BASE=/app/`，
    但脚本可以被绕过（有人直接 `uv build`），所以这里再钉一次。
    """
    bundled = Path(paths.__file__).resolve().parent / paths.WEB_ASSETS_DIRNAME
    index = bundled / "index.html"
    if not index.is_file():
        pytest.skip("src/lab/web_dist 未生成（需先跑 scripts/build_wheel.sh）")

    html = index.read_text(encoding="utf-8")

    assert '="/app/' in html, (
        "包内 index.html 的资源路径不是 /app/ 开头 —— 装完会白屏。"
        "重新构建时用：VITE_BASE=/app/ pnpm exec vite build（或直接跑 scripts/build_wheel.sh）"
    )


def test_bundled_assets_contain_every_file_from_web_dist() -> None:
    """包内产物必须和 `web/dist` 逐个文件对上，不能是上一次构建的残留。

    `cp -R web/dist/. src/lab/web_dist/` 只覆盖不删除，所以 vite 换 hash 文件名
    （`index-D-2fhd1G.js` → `index-Bxxxx.js`）之后，旧的那份会留下。
    用户装到的是一个「有 20 个文件、其中 10 个永不被引用」的包：
    浪费体积，而且让人分不清哪个是当前版本。构建脚本里有 `rm -rf` 先清空，
    这里再核一次集合。
    """
    root = paths.repo_root()
    if root is None:
        pytest.skip("不是仓库检出")
    source = root / "web" / "dist"
    bundled = Path(paths.__file__).resolve().parent / paths.WEB_ASSETS_DIRNAME
    if not source.is_dir() or not bundled.is_dir():
        pytest.skip("web/dist 或 src/lab/web_dist 未生成")

    def _files(base: Path) -> set[str]:
        return {str(p.relative_to(base)) for p in base.rglob("*") if p.is_file()}

    assert _files(bundled) == _files(source)


# ---------------------------------------------------------------- 7) 部署资产
def test_deploy_dir_is_inside_the_package() -> None:
    """部署资产随包分发，所以在 `lab/` 里面 —— 不是仓库根、不是 cwd。"""
    got = paths.deploy_dir()
    assert got == Path(paths.__file__).resolve().parent / paths.DEPLOY_DIRNAME
    assert got.name == "deploy"


def test_compose_file_in_a_checkout_uses_repo_root(monkeypatch: pytest.MonkeyPatch) -> None:
    """开发机读仓库根那份，改完立刻生效 —— 不能被包里上次构建的快照盖住。"""
    monkeypatch.setattr(paths, "repo_root", lambda: Path("/repo"))
    assert paths.compose_file() == Path("/repo") / "compose.yaml"


def test_compose_file_installed_uses_bundled_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "repo_root", lambda: None)
    assert paths.compose_file() == paths.deploy_dir() / "compose.yaml"


def test_migrations_dir_in_a_checkout_uses_repo_alembic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "repo_root", lambda: Path("/repo"))
    assert paths.migrations_dir() == Path("/repo") / "alembic"


def test_migrations_dir_installed_uses_bundled_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    """安装版的迁移脚本在 `lab/deploy/migrations/`，形状要和仓库里一致。"""
    monkeypatch.setattr(paths, "repo_root", lambda: None)
    assert paths.migrations_dir() == paths.deploy_dir() / "migrations"


def test_repo_checkout_actually_has_the_deploy_assets() -> None:
    """检出状态下这两个资产必须真实存在，否则 `lab serve` 一定跑不起来。"""
    root = paths.repo_root()
    if root is None:
        pytest.skip("不是仓库检出")
    assert paths.compose_file().is_file(), "仓库根缺少 compose.yaml"
    migrations = paths.migrations_dir()
    assert (migrations / "env.py").is_file(), "alembic/env.py 缺失"
    assert (migrations / "versions").is_dir(), "alembic/versions/ 缺失"


# ---------------------------------------------------------------- 8) 类型标记
def test_py_typed_marker_is_inside_the_package() -> None:
    """PEP 561：没有这个标记，装出去的包在下游的类型检查器眼里就是 `Any`。

    mypy 在 `pyproject.toml` 里开了 strict、源码也全程标注，但那份严格只在我们
    自己的仓库里有效：别人 `pip install lab` 之后 `from lab.x import y` 拿到的
    是 `Any`，而且**不会有任何提示** —— 是那种「我们做得对，收益却没传出去，
    还查不到」的失效。标记文件必须和包目录同级，放到仓库根没用。
    """
    marker = Path(paths.__file__).resolve().parent / "py.typed"
    assert marker.is_file(), f"{marker} 不存在，装出去的包会丢掉全部类型信息"
    # 关键只是「存在」，但 0 字节的文件在不同工具链里待遇不一致，顺手固定住非空。
    assert marker.stat().st_size > 0


def test_version_comes_from_one_place() -> None:
    """`lab --version` 的版本号必须和 `pyproject.toml` 一致。

    防的是「两个人各自改一处」：版本号只允许有一份真源（`pyproject.toml`），
    代码里现取。这里断言的 `get_version()` 就是 `lab --version` 真正调用的那个。
    """
    import tomllib

    from lab.version import get_version

    root = paths.repo_root()
    if root is None:
        pytest.skip("不是仓库检出，读不到 pyproject.toml")

    with (root / "pyproject.toml").open("rb") as fh:
        declared = tomllib.load(fh)["project"]["version"]
    assert get_version() == declared

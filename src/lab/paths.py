"""应用运行期路径的唯一来源：`LAB_DATA_DIR` → 仓库 `data/` → 平台默认目录（每用户可写）。

`LAB_DATA_DIR` 只认真实环境变量（写进 `.env` 不生效）；导入期零副作用，只算路径、不 mkdir、不读文件。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

#: 平台目录名，必须与 `lab.api.main.APP_NAME` 一致（不能 import：反向依赖成环，改名时两处一起改）。
APP_DIR_NAME = "llm-app-lab"

#: 数据目录的显式覆盖。只认真实环境变量，理由见模块 docstring。
DATA_DIR_ENV = "LAB_DATA_DIR"

#: `.env` 路径的显式覆盖（容器镜像等特殊部署用）。
ENV_FILE_ENV = "LAB_ENV_FILE"

#: 打进 wheel 的前端产物目录名（构建期把 `web/dist` 拷到这里）。
WEB_ASSETS_DIRNAME = "web_dist"

#: 控制台前端产物目录名：检出走 `web/dist-console`，安装版走 wheel 里的 `lab/web_dist_console`。
CONSOLE_ASSETS_DIRNAME = "web_dist_console"

#: 随包分发的部署资产目录名（`compose.yaml` + `migrations/`）。
#: `scripts/build_wheel.sh` 构建期拷入，不进版本库。
DEPLOY_DIRNAME = "deploy"

#: `src/lab/paths.py` -> parents[0]=lab, [1]=src, [2]=仓库根。
_REPO_ROOT_CANDIDATE = Path(__file__).resolve().parents[2]


def repo_root() -> Path | None:
    """仓库根；不是检出（wheel 装进 site-packages）时返回 None。

    判据是 `pyproject.toml` 而不是目录名；也不能改判 `data/` 是否存在 ——
    那是 gitignore 的运行期产物，干净 clone 里没有，会误判成安装版。
    """
    return _REPO_ROOT_CANDIDATE if (_REPO_ROOT_CANDIDATE / "pyproject.toml").is_file() else None


def _platform_data_dir(platform: str, environ: Mapping[str, str], home: Path) -> Path:
    """按各平台惯例算数据目录（纯函数，便于对三个分支写测试）。"""
    if platform == "win32":
        # Windows 上「每用户可写、不进漫游配置」用 LOCALAPPDATA；退到 APPDATA 比退到 home 好。
        win_base = environ.get("LOCALAPPDATA") or environ.get("APPDATA")
        if win_base:
            return Path(win_base) / APP_DIR_NAME
        return home / "AppData" / "Local" / APP_DIR_NAME
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_DIR_NAME
    # 其余按 XDG；空字符串当没设（`XDG_DATA_HOME=` 在导出脚本里很常见）。
    xdg_home = environ.get("XDG_DATA_HOME") or ""
    xdg_base = Path(xdg_home) if xdg_home else home / ".local" / "share"
    return xdg_base / APP_DIR_NAME


def platform_data_dir() -> Path:
    """当前平台的默认数据目录（只算路径，不创建）。"""
    return _platform_data_dir(sys.platform, os.environ, Path.home())


def app_data_dir() -> Path:
    """运行期数据目录（providers.json、uploads/ 等）：LAB_DATA_DIR → 仓库 data/ → 平台目录。"""
    explicit = os.environ.get(DATA_DIR_ENV, "").strip()
    if explicit:
        # 不 resolve()：保持用户给的形式，日志和 lab doctor 里原样回显更好对。
        return Path(explicit).expanduser()
    root = repo_root()
    if root is not None:
        return root / "data"
    return platform_data_dir()


def web_assets_dir() -> Path:
    """前端构建产物目录：检出走仓库 `web/dist`，安装版走打进 wheel 的 `lab/web_dist`。

    检出优先：本地 `uv build` 后包里会留一份构建快照，让它盖住 `web/dist` 会出现
    「改了前端重新 build，页面还是旧的」。
    """
    root = repo_root()
    if root is not None:
        return root / "web" / "dist"
    return Path(__file__).resolve().parent / WEB_ASSETS_DIRNAME


def console_assets_dir() -> Path:
    """控制台前端产物目录：检出走 `web/dist-console`，安装版走 `lab/web_dist_console`（检出优先，理由同上）。"""
    root = repo_root()
    if root is not None:
        return root / "web" / "dist-console"
    return Path(__file__).resolve().parent / CONSOLE_ASSETS_DIRNAME


def env_file() -> Path:
    """`.env` 路径：`LAB_ENV_FILE` → 数据目录（设了 `LAB_DATA_DIR` 时）→ 仓库根。

    判据是环境变量是否设了（不是数据目录里 `.env` 是否存在，否则 `lab init --data-dir` 回退仓库根）；本函数在 `config.py` 导入期求值，之后改环境变量不影响已加载 Settings。
    """
    explicit = os.environ.get(ENV_FILE_ENV, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    # 显式指定了数据目录 → `.env` 跟着搬过去，和 providers.json / uploads/ 同目录。
    if os.environ.get(DATA_DIR_ENV, "").strip():
        return app_data_dir() / ".env"
    root = repo_root()
    if root is not None:
        return root / ".env"
    return app_data_dir() / ".env"


# 部署资产在装成 wheel 后也必须找得到：compose 是 `lab serve` 拉起数据库的唯一途径，
# 迁移是判断 schema 是否最新的唯一来源；和 `web_assets_dir()` 一样检出优先。
def deploy_dir() -> Path:
    """安装版随包分发的部署资产目录（`lab/deploy/`）。"""
    return Path(__file__).resolve().parent / DEPLOY_DIRNAME


def compose_file() -> Path:
    """`compose.yaml` 路径：检出用仓库根，安装版用随包那份。

    项目名 `llm-gateway` 不能改：数据卷全名是 `<project>_pgdata`，改名等于换新卷。
    """
    root = repo_root()
    if root is not None:
        return root / "compose.yaml"
    return deploy_dir() / "compose.yaml"


def migrations_dir() -> Path:
    """alembic 迁移脚本目录：检出用仓库 `alembic/`，安装版用随包那份。

    目录形状必须和仓库一致（`env.py` / `script.py.mako` / `versions/`）。
    """
    root = repo_root()
    if root is not None:
        return root / "alembic"
    return deploy_dir() / "migrations"

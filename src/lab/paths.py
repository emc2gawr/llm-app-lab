"""W8-A1：应用运行期路径的**唯一来源**。

为什么需要这个模块：`Path(__file__).resolve().parents[3]` 只在 **editable 安装**
（`uv run` / `uv sync`）下等于仓库根。一旦把项目打成 wheel 装进 site-packages，
`parents[3]` 会变成 `<venv>/lib/python3.12` 之类的目录 —— 于是
`data/providers.json`、`data/uploads/`、`web/dist` 全部指向不存在的路径，
而且是**静默失效**：不抛异常，用户看到的是「我配的 provider 没了」「上传的文件
不见了」，接口仍然返回 200。这类 bug 比崩溃难查得多。

所以这里把「路径从哪来」收敛成一条规则，其他地方只许调用，不许自己拼 `parents[N]`：

    LAB_DATA_DIR 环境变量（显式指定，优先级最高）
        |
        | 没设
        v
    仓库检出（旁边有 pyproject.toml）-> <仓库>/data    开发机 / CI 的行为不变
        |
        | 不是检出（已经装进 site-packages）
        v
    平台默认目录                                       装完就能跑

**故意不 import `lab.core.config`**：config 要调 `env_file()` 才能定位 `.env`，
反过来 paths 依赖 config 就成环了。因此 `LAB_DATA_DIR` 只从**真实环境变量**读，
不读 `.env`（想改数据目录就 `LAB_DATA_DIR=/x lab serve`，或写进 shell 配置）。
这个限制是真实的：把 `LAB_DATA_DIR` 写进 `.env` 不会生效，`.env.example` 里写明了。

**导入期零副作用**：所有函数只算路径，不 `mkdir`、不读文件、不抛异常。理由是
`config.py` 会在 class body 里调一次 `env_file()`；如果导入期建目录，那么
`--help`、`alembic heads` 这种只想打印帮助的命令也会去动用户磁盘。建目录的责任
留在真正写文件的地方（`store.save_all()` / `save_upload()` 本来就有 `mkdir`）。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

#: 平台目录名。必须和 `lab.api.main.APP_NAME` 是同一个字符串，但**不能 import 它**：
#: `main.py` 会 import 本模块（拿 `web_assets_dir`），反向 import 成环。改名时两处一起改。
APP_DIR_NAME = "llm-app-lab"

#: 数据目录的显式覆盖。只认真实环境变量，理由见模块 docstring。
DATA_DIR_ENV = "LAB_DATA_DIR"

#: `.env` 路径的显式覆盖。容器镜像和特殊部署用得到；正常情况不用碰。
ENV_FILE_ENV = "LAB_ENV_FILE"

#: 打进 wheel 的前端产物目录名（A2 把 `web/dist` 拷到这里再打包）。
WEB_ASSETS_DIRNAME = "web_dist"

#: `src/lab/paths.py` -> parents[0]=lab, [1]=src, [2]=仓库根。
_REPO_ROOT_CANDIDATE = Path(__file__).resolve().parents[2]


def repo_root() -> Path | None:
    """仓库根；不是检出（wheel 装进 site-packages）时返回 `None`。

    判据用 `pyproject.toml` 而不是目录名：clone 下来的目录可能叫
    `llm-app-lab-main`，名字不可靠；构建元数据一定在根上。

    也不能改判 `parents[2] / "data"` 是否存在 —— 那个目录是 gitignore 的运行期
    产物，干净 clone 里根本没有，用它判会「第一次运行前认为自己是安装版」，
    然后跑到平台目录去建一份空数据，用户原来的数据看起来就丢了。
    """
    return _REPO_ROOT_CANDIDATE if (_REPO_ROOT_CANDIDATE / "pyproject.toml").is_file() else None


def _platform_data_dir(platform: str, environ: Mapping[str, str], home: Path) -> Path:
    """按各平台惯例算出数据目录（纯函数，方便对三个分支都写测试）。

    不引入 `platformdirs` 依赖：只有三个分支、每个三行，为一个 app 名多加一个
    依赖不划算，而且平台默认值的差异恰恰是这里最需要能被测试钉住的东西。
    """
    if platform == "win32":
        # Windows 上"每用户可写、不进漫游配置"的正确位置是 LOCALAPPDATA。
        # 退到 APPDATA（漫游）比退到 home 好：漫游至少还是用户目录。
        win_base = environ.get("LOCALAPPDATA") or environ.get("APPDATA")
        if win_base:
            return Path(win_base) / APP_DIR_NAME
        return home / "AppData" / "Local" / APP_DIR_NAME
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_DIR_NAME
    # 其余按 XDG 规范。空字符串要当没设（`XDG_DATA_HOME=` 在导出脚本里很常见）。
    xdg_home = environ.get("XDG_DATA_HOME") or ""
    xdg_base = Path(xdg_home) if xdg_home else home / ".local" / "share"
    return xdg_base / APP_DIR_NAME


def platform_data_dir() -> Path:
    """当前平台的默认数据目录（只算路径，不创建）。"""
    return _platform_data_dir(sys.platform, os.environ, Path.home())


def app_data_dir() -> Path:
    """运行期数据目录：`providers.json`、`uploads/`、以后的会话日志都挂在这下面。

    三级优先：`LAB_DATA_DIR` -> 仓库 `data/` -> 平台目录。
    """
    explicit = os.environ.get(DATA_DIR_ENV, "").strip()
    if explicit:
        # 不 `.resolve()`：保持用户给的形式，日志和 `lab doctor` 里原样回显更好对。
        return Path(explicit).expanduser()
    root = repo_root()
    if root is not None:
        return root / "data"
    return platform_data_dir()


def web_assets_dir() -> Path:
    """前端构建产物目录。

    开发检出走仓库 `web/dist`（`vite build` 的产物，gitignore 的）；
    安装版走打进 wheel 的 `lab/web_dist`（A2 负责在构建时把产物拷进去）。

    **检出优先**是刻意的：开发机本地跑过 `uv build` 之后 `src/lab/web_dist/`
    里会留一份构建时的快照，如果让它盖住 `web/dist`，就会出现
    「改了前端、重新 build，页面还是旧的」—— 和容器里 `/app/` 那个坑是同一类。
    """
    root = repo_root()
    if root is not None:
        return root / "web" / "dist"
    return Path(__file__).resolve().parent / WEB_ASSETS_DIRNAME


def env_file() -> Path:
    """`.env` 的路径：`LAB_ENV_FILE` -> 检出用仓库根 -> 安装版用数据目录里那份。

    安装版把 `.env` 放在数据目录里，是因为那是唯一一个「用户可写、且我们已知」
    的位置；wheel 装进 site-packages 之后仓库根根本不存在。

    注意本函数在 `config.py` 里是**导入期**求值的（`env_file=env_file()`），
    所以之后再改 `LAB_DATA_DIR` 或 `LAB_ENV_FILE` 不会改变已加载的 Settings。
    测试要用不同的环境变量就得 `get_settings.cache_clear()` + reload，
    `tests/api/test_api_auth.py` 已经是这么做的。
    """
    explicit = os.environ.get(ENV_FILE_ENV, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    root = repo_root()
    if root is not None:
        return root / ".env"
    return app_data_dir() / ".env"

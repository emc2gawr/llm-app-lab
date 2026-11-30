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

#: 控制台（网关管理台）的前端产物目录名。和 `WEB_ASSETS_DIRNAME` 同款：
#: 检出走 `web/dist-console`，安装版走打进 wheel 的 `lab/web_dist_console`。
#: 单独一个常量而不是复用上面那个：两个前端各有各的产物，可以只装一个。
CONSOLE_ASSETS_DIRNAME = "web_dist_console"

#: W8-A4：随包分发的部署资产目录名（`compose.yaml` + `migrations/`）。
#: `scripts/build_wheel.sh` 在打包前把仓库根的 `compose.yaml` 和 `alembic/`
#: 拷进来，规则和 `web_dist` 完全一样：**构建期拷贝，不进版本库**。
#: 不用「移到 src 下」是因为那样会牵动 check.sh 的 lint 路径、mypy 的 files、
#: 以及覆盖率统计口径 —— 三处都是为了让「仓库里只有一份迁移脚本」这件事
#: 只用一个拷贝步骤换掉，不划算。
DEPLOY_DIRNAME = "deploy"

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


def console_assets_dir() -> Path:
    """控制台（网关管理台）的前端产物目录。

    和 `web_assets_dir()` 同款三级思路，只是目录不同：检出走仓库
    `web/dist-console`（`vite.console.config.ts` 的 outDir），安装版走打进
    wheel 的 `lab/web_dist_console`。**检出优先**的理由也一样：本地跑过
    `uv build` 之后包里那份构建快照不该盖住刚 build 出来的产物。
    """
    root = repo_root()
    if root is not None:
        return root / "web" / "dist-console"
    return Path(__file__).resolve().parent / CONSOLE_ASSETS_DIRNAME


def env_file() -> Path:
    """`.env` 的路径：`LAB_ENV_FILE` -> 数据目录 -> 仓库根。

    规则是「**配置跟着数据走**」：一旦用 `LAB_DATA_DIR` 指定了数据目录，
    `.env` 就放在那个目录里。否则 `lab init --data-dir D:\\lab` 会把
    `uploads/` 建到 `D:\\lab`，却把 `.env` 留在仓库根 —— 用户以为整个应用
    搬过去了，实际只搬了一半，删掉仓库后配置就没了。

    没设 `LAB_DATA_DIR` 时：
      - 开发检出用仓库根的 `.env`（开发机上那份 `.env` 已经在那里了，
        强行要求 `lab init` 才能跑会打乱现有工作流）；
      - 安装版用数据目录里的那份（wheel 装进 site-packages 之后仓库根不存在，
        数据目录是唯一一个「用户可写、且我们已知」的位置）。

    判据是**环境变量有没有设**，不是「数据目录里的 `.env` 在不在」：
    用后者的话，`lab init --data-dir 新目录` 会因为那里还没有 `.env`
    而回退到仓库根，于是 init 报「已存在，跳过」，永远建不出新配置。

    注意本函数在 `config.py` 里是**导入期**求值的（`env_file=env_file()`），
    所以之后再改 `LAB_DATA_DIR` 或 `LAB_ENV_FILE` 不会改变已加载的 Settings。
    测试要用不同的环境变量就得 `get_settings.cache_clear()` + reload，
    `tests/api/test_api_auth.py` 已经是这么做的。
    """
    explicit = os.environ.get(ENV_FILE_ENV, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    # 显式指定了数据目录 -> `.env` 跟着搬过去，和 providers.json / uploads/
    # 待在同一个目录里。没有这一条，`--data-dir` 就是半个开关。
    if os.environ.get(DATA_DIR_ENV, "").strip():
        return app_data_dir() / ".env"
    root = repo_root()
    if root is not None:
        return root / ".env"
    return app_data_dir() / ".env"


# ---------------------------------------------------------------- W8-A4：部署资产
# `compose.yaml` 与 `alembic/`（迁移脚本）都必须在装成 wheel 之后还能找到：
# 前者是 `lab serve` 拉起数据库的唯一途径，后者是 `lab serve` / `lab doctor`
# 判断「schema 是不是最新的」的唯一真相来源。缺任何一个，装完都跑不起来。
#
# 和 `web_assets_dir()` 一样**检出优先**，理由也一样：开发机改完 `compose.yaml`
# 或新增迁移，如果被 `src/lab/deploy/` 里上次构建的快照盖住，就是
# 「改了没生效」——这类 bug 会被误认为代码写错了，实际是读到旧文件。
def deploy_dir() -> Path:
    """安装版随包分发的部署资产目录（`lab/deploy/`）。"""
    return Path(__file__).resolve().parent / DEPLOY_DIRNAME


def compose_file() -> Path:
    """`compose.yaml` 的路径：检出用仓库根，安装版用随包的那份。

    **compose 文件里的 `name: llm-gateway` 不能改**：数据卷 `pgdata` 的全名是
    `<project>_pgdata`，改项目名等于换一个新卷 —— 用户已有文档全部「消失」
    （其实还在旧卷里，但界面和数据接口都看不到）。这是数据丢失级的坑。
    """
    root = repo_root()
    if root is not None:
        return root / "compose.yaml"
    return deploy_dir() / "compose.yaml"


def migrations_dir() -> Path:
    """alembic 迁移脚本目录：检出用仓库 `alembic/`，安装版用随包的那份。

    目录形状必须和仓库里一致（`env.py` / `script.py.mako` / `versions/`），
    因为 alembic 的 `script_location` 认的就是这个结构。
    """
    root = repo_root()
    if root is not None:
        return root / "alembic"
    return deploy_dir() / "migrations"

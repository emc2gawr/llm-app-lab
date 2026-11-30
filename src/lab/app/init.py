"""W8-A3：`lab init` —— 把「第一次运行」变成一条命令。

这个命令只做三件必须做的事，每件都对应一个真实会卡住用户的点：

1. **建数据目录**（含 `uploads/`）。不建的话第一次上传文件会在
   `save_upload()` 里失败，而那个错误是 `FileNotFoundError`，用户看不懂。
2. **生成 `.env` 模板**。模型与密钥不在这里（W12 起在设置页），模板只列
   embedding / 数据库 / `API_TOKEN` 三块。不生成的话这些项全是默认值，
   用户既不知道该改哪几个，也不知道 `EMBEDDING_PROVIDER=hash` 意味着什么。
3. **跑迁移到 head**。不跑的话建库成功但四张表不存在，第一个上传请求 500。

**幂等是硬要求**：用户会重复跑（改了数据目录、Docker 晚启动了、忘了填 key）。
所以每一件都先判再做，且**绝不覆盖已有 `.env`** —— 那里面是用户的
embedding key 和数据库地址，覆盖等于删掉他的配置。
"""

from __future__ import annotations

import argparse
import os

from lab import paths
from lab.app import docker as docker_mod
from lab.app import migrations as migrations_mod
from lab.app import output as out

#: `.env` 模板。刻意**只留应用模式真正需要的东西**：
#:
#: - 模型**不在这里**：W12 起模型和密钥都由设置页写进 `data/providers.json`，
#:   换一家中转站不用改文件、不用重启；
#: - `EMBEDDING_PROVIDER`：默认 `api` 要 DashScope key，而第一次用的人通常没有；
#:   切成 `hash` 就能零配置启动（向量是假的，但界面、上传、检索链路都能跑通），
#:   等配好 key 再改回来。这是「先让它跑起来」和「配好再用」的折中。
#: - `DATABASE_URL`：默认值与 `compose.yaml` 一致，不用改；
#: - `API_TOKEN`：留空即可（本地单机不需要）。
#:
#: 没有抄整个 `.env.example`：那 117 行里 80% 是调优参数（批次大小、超时、
#: 精排候选数），第一次运行的人看到只会困惑「这些我该填吗」。模板是**起点**，
#: 不是文档；想要的项可以从 `.env.example` 抄过来。
_ENV_TEMPLATE = """\
# LLM App Lab 配置。由 `lab init` 生成。
#
# 模型不写在这个文件里：启动后打开 Web 界面 → 设置 → 模型提供商，
# 添加一个 OpenAI 兼容的 API（地址 + 密钥），保存即生效。
# 完整参数说明见仓库里的 .env.example。

# --- 向量化（知识库 / 检索 / 问答要用）---
# hash  = 确定性假向量，零配置可跑，但没有语义（只适合先看界面）
# api   = DashScope text-embedding-v3，需要 EMBEDDING_API_KEY
EMBEDDING_PROVIDER=hash
EMBEDDING_API_KEY=

# --- 数据库 ---
# 与 compose.yaml 里的 postgres 服务保持一致，不用改。
DATABASE_URL=postgresql+psycopg://llm:llm_dev_pw@127.0.0.1:5432/llm

# --- 访问令牌 ---
# 留空 = 不校验（本地单机）。填了的话，前端要带 X-API-Token。
API_TOKEN=
"""


def run_init(args: argparse.Namespace) -> int:
    """建目录 -> 写 `.env`（不存在才写）-> 跑迁移。返回进程退出码。"""
    data_dir_override: str | None = getattr(args, "data_dir", None)
    no_migrate: bool = bool(getattr(args, "no_migrate", False))

    # `--data-dir` 通过环境变量生效，而不是直接传给下面的函数。
    # 理由：`app_data_dir()` / `env_file()` 都从这个变量读，先设它再算路径，
    # 整条链就是一致的；否则要额外给每个函数加参数，还容易漏掉一处。
    # 副作用是 `lab init --data-dir X` 之后本进程内的 paths 都指向 X —— 这正是
    # 我们想要的，且进程马上就退出了。
    if data_dir_override:
        os.environ[paths.DATA_DIR_ENV] = data_dir_override

    data_dir = paths.app_data_dir()
    env_path = paths.env_file()
    out.head("初始化 LLM App Lab")

    # ---------------------------------------------------------------- 1) 目录
    uploads = data_dir / "uploads"
    created_dir = not data_dir.is_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    uploads.mkdir(parents=True, exist_ok=True)
    # 用「本来在不在」决定说的是「已创建」还是「已存在」，而不是笼统说「就绪」：
    # 用户重复跑时要能看出这次到底做了什么。
    if created_dir:
        out.ok(f"数据目录已创建：{data_dir}")
    else:
        out.info(f"数据目录已存在：{data_dir}")
    out.info(f"上传目录：{uploads}", level=2)

    # ---------------------------------------------------------------- 2) .env
    if env_path.is_file():
        out.info(f"配置文件已存在，跳过：{env_path}")
    else:
        env_path.parent.mkdir(parents=True, exist_ok=True)
        # `newline="\n"`：Windows 上默认会写 CRLF，python-dotenv 能读，
        # 但用户用记事本/编辑器看时多出的 \r 会在某些工具里变成可见字符。
        # 统一 LF，和 .env.example 保持一致。
        env_path.write_text(_ENV_TEMPLATE, encoding="utf-8", newline="\n")
        out.ok(f"配置文件已生成：{env_path}")

    # ---------------------------------------------------------------- 3) 迁移
    migrated = False
    if no_migrate:
        out.info("已跳过数据库迁移（--no-migrate）")
    else:
        migrated = _try_migrate()

    # ---------------------------------------------------------------- 下一步
    out.head("下一步")
    out.step("1. 运行 lab serve")
    out.step("2. 打开 Web 界面 → 设置 → 模型提供商，添加一个 API（地址 + 密钥）")
    if not migrated and not no_migrate:
        out.step("（数据库还没迁移：lab serve 启动时会自动跑，或手动 lab init 重试）")

    # 退出码：写了 `.env` 时用户还有一步要做，但那不算失败 —— 返回 0，
    # 否则脚本里 `lab init && lab serve` 会直接断掉。
    return 0


def _try_migrate() -> bool:
    """连库跑迁移。失败只提示、不返回非 0。

    **为什么失败不算错**：`lab init` 的常见用法是「先 init 建好目录和配置，
    等会儿再 serve」。这时候 Docker 可能还没启动，连不上库是**预期内**的。
    如果这里返回 1，用户会以为 init 失败了，而其实目录和 `.env` 都已经好了。
    真正需要库的时候（`lab serve`）会再跑一次迁移，那一次失败会明确报错。
    """
    compose = paths.compose_file()
    if not compose.is_file():
        out.warn(f"找不到 compose.yaml（{compose}），跳过数据库迁移")
        return False

    if docker_mod.docker_cli() is None:
        out.warn("未检测到 Docker，跳过数据库迁移（lab serve 时也能跑）")
        return False
    if not docker_mod.daemon_running():
        out.warn("Docker 守护进程未运行，跳过数据库迁移（先打开 Docker Desktop）")
        return False

    info = migrations_mod.upgrade_to_head(compose=compose, migrations=paths.migrations_dir())
    if info.ok:
        if info.already_current:
            out.info(f"数据库已是最新（{info.head}）")
        else:
            out.ok(f"数据库已迁移到 {info.head}")
        return True
    out.warn(f"数据库迁移失败：{info.message}")
    out.info("可以稍后再跑一次 lab init，或直接 lab serve（它会先迁移再启动）", level=2)
    return False


__all__ = ["run_init"]

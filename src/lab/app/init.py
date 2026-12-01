"""`lab init`：建数据目录、生成 `.env` 模板、跑迁移到 head。

幂等是硬要求：每步先判再做，绝不覆盖已有 `.env`（那里面有用户的 key 与数据库地址）。"""

from __future__ import annotations

import argparse
import os

from lab import paths
from lab.app import docker as docker_mod
from lab.app import migrations as migrations_mod
from lab.app import output as out

#: `.env` 模板：只列真正需要的项；模型与密钥在设置页（`data/providers.json`）。
#: `EMBEDDING_PROVIDER=hash` 可零配置启动：向量是假的，但界面、上传、检索链路都能跑通。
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

    # --data-dir 先写进环境变量：paths 各函数都从它读，先设再算路径整条链才一致。
    if data_dir_override:
        os.environ[paths.DATA_DIR_ENV] = data_dir_override

    data_dir = paths.app_data_dir()
    env_path = paths.env_file()
    out.head("初始化 LLM App Lab")

    uploads = data_dir / "uploads"
    created_dir = not data_dir.is_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    uploads.mkdir(parents=True, exist_ok=True)
    # 用「本来在不在」区分「已创建」/「已存在」：重复跑时能看出这次做了什么。
    if created_dir:
        out.ok(f"数据目录已创建：{data_dir}")
    else:
        out.info(f"数据目录已存在：{data_dir}")
    out.info(f"上传目录：{uploads}", level=2)

    if env_path.is_file():
        out.info(f"配置文件已存在，跳过：{env_path}")
    else:
        env_path.parent.mkdir(parents=True, exist_ok=True)
        # 统一 LF：Windows 默认写 CRLF，某些工具里 \r 会变成可见字符。
        env_path.write_text(_ENV_TEMPLATE, encoding="utf-8", newline="\n")
        out.ok(f"配置文件已生成：{env_path}")

    migrated = False
    if no_migrate:
        out.info("已跳过数据库迁移（--no-migrate）")
    else:
        migrated = _try_migrate()

    out.head("下一步")
    out.step("1. 运行 lab serve")
    out.step("2. 打开 Web 界面 → 设置 → 模型提供商，添加一个 API（地址 + 密钥）")
    if not migrated and not no_migrate:
        out.step("（数据库还没迁移：lab serve 启动时会自动跑，或手动 lab init 重试）")

    # 退出码 0：写了 `.env` 也不算失败，否则脚本里 `lab init && lab serve` 会断掉。
    return 0


def _try_migrate() -> bool:
    """连库跑迁移；失败只提示不返回非 0 —— 没开 Docker 时连不上是预期内的，真报错留给 `lab serve`。"""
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

# syntax=docker/dockerfile:1.7
#
# 多阶段构建：builder 里装依赖、编译字节码，runtime 只搬 .venv。
# 为什么值得分两阶段：
#   1. runtime 里没有 pip/编译器/uv 缓存，镜像更小，攻击面也更小；
#   2. 依赖层与源码层分开，只改业务代码时不用重装依赖；
#   3. 用 uv + lockfile + --frozen：镜像里装的版本和 CI/本地完全一致，不会在构建时悄悄解析出新版本。
#
# 坑（写在最前面）：.env 绝不进镜像 —— 见 .dockerignore 第一段。
# 需要密钥就运行时注入（docker run -e / compose env_file / 编排平台的 secret）。

ARG PYTHON_VERSION=3.12

# 单独给 uv 一个 stage 别名：`COPY --from=<镜像名>:${ARG}` 里的 ARG 不会被展开，
# 用别名既绕开这个限制，也把 uv 版本钉在一处。
FROM ghcr.io/astral-sh/uv:0.13.5 AS uv

# ---------------- builder ----------------
FROM python:${PYTHON_VERSION}-slim AS builder

# 只从 uv 官方镜像里取二进制，不额外装 pip 包
COPY --from=uv /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# 先只拷依赖清单：这一步的缓存只跟 pyproject/uv.lock 挂钩，改代码不会让它失效
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# 再拷源码并安装项目本身（console script `lab` 也在这一步进 .venv/bin）
# --no-editable 是关键：uv sync 默认把项目以「可编辑」方式装成 /app/src/lab.pth 软链，
# runtime 阶段没有 src/ 就会 ModuleNotFoundError: No module named 'lab'。
# 装成 wheel 后包和包内数据（src/lab/data/pricing.json）都进了 site-packages。
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

# ---------------- runtime ----------------
FROM python:${PYTHON_VERSION}-slim AS runtime

# PYTHONUNBUFFERED：不缓冲 stdout，容器日志才能实时看到（否则 JSON 日志会攒着）
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH"

# 非 root：容器被拿下之后，攻击者的权限从 root 降到一个没有 shell、没有 sudo 的系统用户
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv /app/.venv

USER app
EXPOSE 8000

# 健康检查用 python 而不是 curl：slim 镜像里没有 curl，为一次健康检查多装一个包不划算
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"

# --factory：应用是 create_app() 工厂函数，不给这个参数 uvicorn 会把函数本身当 app 对象
CMD ["uvicorn", "lab.api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

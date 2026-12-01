# syntax=docker/dockerfile:1.7
#
# 多阶段构建：builder 装依赖、web 构建前端，runtime 只搬产物（无 node / pip）。
# 密钥运行时注入，不进镜像（见 .dockerignore）。

ARG PYTHON_VERSION=3.12

# uv 用固定 tag 的 stage 别名：`COPY --from=<镜像>:${ARG}` 不会展开 ARG。
FROM ghcr.io/astral-sh/uv:0.13.5 AS uv

# ---------------- builder ----------------
FROM python:${PYTHON_VERSION}-slim AS builder

# 只从 uv 官方镜像里取二进制，不额外装 pip 包
COPY --from=uv /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# 依赖层单独缓存：只改源码时不会重装依赖。
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# --no-editable 必须保留：可编辑安装指向 /app/src，runtime 没有 src/ 会报
# ModuleNotFoundError: No module named 'lab'。
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

# ---------------- web ----------------
# 仅用于构建静态产物，运行期不需要 node。
FROM node:24-slim AS web

WORKDIR /web
# 用 corepack 保证 pnpm 版本与 packageManager 一致。
RUN corepack enable

# 依赖单独成层：改源码不会重跑 pnpm install。
COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

COPY web/ ./

# base 必须是 /app/，否则 index.html 的 /assets/* 会 404 白屏。
ARG VITE_BASE=/app/
ENV VITE_BASE=${VITE_BASE}
RUN pnpm build

# 控制台入口：独立产物，同样在此 stage 构建。
RUN pnpm build:console

# ---------------- runtime ----------------
FROM python:${PYTHON_VERSION}-slim AS runtime

# 不缓冲 stdout，容器日志才实时可见。
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH"

# 非 root 运行（无 shell、无 sudo）。
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv /app/.venv

# COPY 以 root 执行：必须在 USER app 之前 + --chown，否则 app 读不到。
COPY --from=web --chown=app:app /web/dist /app/web/dist
COPY --from=web --chown=app:app /web/dist-console /app/web/dist-console

# 安装版布局下无法从 __file__ 推仓库根，产物位置必须显式给。
ENV WEB_DIST=/app/web/dist
ENV CONSOLE_DIST=/app/web/dist-console

# 数据目录（providers.json / settings.json / sqlite / uploads / workspaces）。
# 不显式指定会落到 /app/.local，属主 root、app 用户写入即 500；必须预先 chown。
# 持久化：docker run -v llm-data:/app/data ...（卷继承这里的属主）
ENV LAB_DATA_DIR=/app/data
RUN mkdir -p /app/data && chown app:app /app/data

# 入口脚本先迁移再起服务；--chown 让 app 用户可执行。
COPY --chown=app:app docker-entrypoint.sh /usr/local/bin/docker-entrypoint

USER app
EXPOSE 8000

# slim 镜像没有 curl，用 python 做健康检查。
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"

# --factory：应用是 create_app() 工厂函数。
ENTRYPOINT ["/usr/local/bin/docker-entrypoint"]
CMD ["uvicorn", "lab.api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

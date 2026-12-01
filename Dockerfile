# syntax=docker/dockerfile:1.7
#
# 多阶段构建：builder 里装依赖、编译字节码，web 里构建前端，runtime 只搬产物。
# 为什么值得分两阶段：
#   1. runtime 里没有 pip/编译器/uv 缓存，镜像更小，攻击面也更小；
#   2. 依赖层与源码层分开，只改业务代码时不用重装依赖；
#   3. 用 uv + lockfile + --frozen：镜像里装的版本和 CI/本地完全一致，不会在构建时悄悄解析出新版本；
#   4. 前端单独一个 stage：node 只在构建镜像时需要，运行镜像里不该出现 node_modules（几百 MB）。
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

# ---------------- web ----------------
# 只为了跑 `pnpm build` 而存在。产物是一个纯静态目录，运行期完全不需要 node。
FROM node:24-slim AS web

WORKDIR /web
# corepack 自带在 node 镜像里，用它拉起 packageManager 指定的 pnpm 版本，
# 不用 `npm i -g pnpm`（那个装的版本和本地/CI 可能不一致）。
RUN corepack enable

# 先只拷锁文件：这一层的缓存只跟 package.json / pnpm-lock.yaml 挂钩。
# 改一行 src 下的 tsx 不会让 `pnpm install` 重跑，构建时间从分钟级回到秒级。
COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

COPY web/ ./

# base 必须是 /app/：产物挂在 /app 下，如果 base 还是默认的 /，
# index.html 里的 `/assets/index-xxx.js` 会去根路径找，浏览器直接 404 白屏。
ARG VITE_BASE=/app/
ENV VITE_BASE=${VITE_BASE}
RUN pnpm build

# 控制台是第二个入口：独立配置、独立产物（`dist-console`，base 相对路径）。
# runtime 里没有 node，所以必须在同一个 web stage 里构建好、再整目录拷过去。
RUN pnpm build:console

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

# 前端静态产物。必须放在 `USER app` 之前：COPY 以 root 执行，
# --chown 把属主交给 app，之后 app 用户才能读到（放在 USER app 之后就得靠 root 补权限）。
COPY --from=web --chown=app:app /web/dist /app/web/dist
# 控制台静态产物（挂 /console）。同样必须在 USER app 之前拷。
COPY --from=web --chown=app:app /web/dist-console /app/web/dist-console

# 告诉后端去哪里找产物。不能靠 `Path(__file__).parents[3]`：容器里 .venv 装在
# site-packages 下，那个路径算出来是 /app/.venv/lib/python3.12，不是仓库根。
ENV WEB_DIST=/app/web/dist
# 同一个理由：安装版布局下 paths.console_assets_dir() 算不到末级目录，只能由环境变量指。
ENV CONSOLE_DIST=/app/web/dist-console

# 数据目录（providers.json / settings.json / 三个 sqlite / uploads / workspaces）。
# 不设 LAB_DATA_DIR 时 paths.app_data_dir() 走「平台目录」，而 HOME 被 useradd 指到了
# /app，于是落到 /app/.local/share/llm-app-lab —— 祖先目录 /app 是 root:root 0755，
# 非 root 的 app 用户一写就 PermissionError。实测：PUT /admin/settings/working-directory 返回 500。
# 所以显式落到 /app/data 并预建、预授权（必须在 USER app 之前，chown 要 root 才行）。
# 持久化用命名卷挂上来即可，卷会继承这里的属主：
#   docker run -v llm-data:/app/data ...
ENV LAB_DATA_DIR=/app/data
RUN mkdir -p /app/data && chown app:app /app/data

# 入口脚本负责「先迁移、再起服务」。COPY 必须带 --chown：脚本要能被 app 用户执行。
COPY --chown=app:app docker-entrypoint.sh /usr/local/bin/docker-entrypoint

USER app
EXPOSE 8000

# 健康检查用 python 而不是 curl：slim 镜像里没有 curl，为一次健康检查多装一个包不划算
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"

# --factory：应用是 create_app() 工厂函数，不给这个参数 uvicorn 会把函数本身当 app 对象
ENTRYPOINT ["/usr/local/bin/docker-entrypoint"]
CMD ["uvicorn", "lab.api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

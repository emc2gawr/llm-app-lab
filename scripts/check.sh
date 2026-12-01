#!/usr/bin/env bash
# 本地质量门禁：一条命令 = CI 的 check job（.github/workflows/ci.yml）。
# 用法：bash scripts/check.sh
#
# 为什么不写 `uv run --frozen`：本地开发时你可能刚改完 pyproject.toml，
# 希望 uv 顺手把 lock 更新掉；CI 里才强制 --frozen 保证可复现。
set -e
cd "$(dirname "$0")/.."

# ruff 覆盖 alembic/ 与 scripts/：pre-commit 里的 ruff hook 是全仓库生效的。
# 如果这里只查 src tests，就会出现"check.sh 绿 → git commit 被 pre-commit 重排"的错配。
# mypy 仍然只看 src tests —— 那两个目录没有类型注解约定，要求它们 strict 没有性价比。
LINT_PATHS="src tests alembic scripts"

echo "==> ruff check"
uv run ruff check $LINT_PATHS

echo "==> ruff format --check"
uv run ruff format --check $LINT_PATHS

echo "==> mypy"
uv run mypy src tests

echo "==> pytest + coverage gate"
uv run pytest --cov

# 控制台是第二个前端入口：构建失败/产物 base 不对，`/console/` 就是白屏 404，
# 而后端测试全绿 —— 这类问题只能靠这一步拦。放在 pytest 之后：后端测试不需要它，
# 先跑快的、再看慢的。
echo "==> console build"
if ! command -v pnpm > /dev/null 2>&1; then
  if [ -x "$HOME/.local/node/bin/pnpm" ]; then
    export PATH="$HOME/.local/node/bin:$PATH"
  else
    echo "ERROR: 找不到 pnpm。装 node 后重试（CI 里由 setup-node 提供）。" >&2
    exit 1
  fi
fi
( cd web && pnpm build:console )
if ! grep -q '="./' web/dist-console/index.html; then
  echo "ERROR: web/dist-console/index.html 里的资源路径不是相对路径（base 必须是 \"./\"）。" >&2
  exit 1
fi

# 聊天端是第一个入口，挂在后端 /app/ 下：base 必须由 VITE_BASE 给。普通
# `pnpm build`（base 默认 `/`）生成的 index.html 引用 /assets/...，部署到 /app/
# 就是白屏，而所有后端测试仍然全绿 —— W12 踩过一次，只能靠这一步拦。
echo "==> app build (VITE_BASE=/app/)"
( cd web && VITE_BASE=/app/ pnpm build )
if ! grep -q 'src="/app/assets/' web/dist/index.html; then
  echo "ERROR: web/dist/index.html 引用的不是 /app/assets/（检查 VITE_BASE=/app/）。" >&2
  exit 1
fi

# 随包产物必须与构建产物成对（tests/unit/test_paths.py 断言两边文件集合完全相等）。
# 这里顺手同步，免得「刚构建完就撞上那条测试」——它拦的是漏同步，不是漏构建。
python3 - <<'PY'
import shutil
from pathlib import Path

for src, dst in (("web/dist", "src/lab/web_dist"), ("web/dist-console", "src/lab/web_dist_console")):
    source, target = Path(src), Path(dst)
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target)
    print(f"    synced {src} -> {dst}")
PY

echo "==> ALL CHECKS PASSED"

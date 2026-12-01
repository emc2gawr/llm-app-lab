#!/usr/bin/env bash
# 本地质量门禁，等同于 CI 的 check job。用法：bash scripts/check.sh
set -e
cd "$(dirname "$0")/.."

# ruff 范围与 pre-commit 一致（含 alembic/、scripts/），否则会出现
# check.sh 绿但 commit 被 pre-commit 重排；mypy 只看 src tests。
LINT_PATHS="src tests alembic scripts"

echo "==> ruff check"
uv run ruff check $LINT_PATHS

echo "==> ruff format --check"
uv run ruff format --check $LINT_PATHS

echo "==> mypy"
uv run mypy src tests

echo "==> pytest + coverage gate"
uv run pytest --cov

# 两个前端入口都要构建：base 不对时 /console/ 或 /app/ 白屏，后端测试仍是绿的。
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

# /app/ 的 base 必须由 VITE_BASE 给，否则引用 /assets/* 会 404。
echo "==> app build (VITE_BASE=/app/)"
( cd web && VITE_BASE=/app/ pnpm build )
if ! grep -q 'src="/app/assets/' web/dist/index.html; then
  echo "ERROR: web/dist/index.html 引用的不是 /app/assets/（检查 VITE_BASE=/app/）。" >&2
  exit 1
fi

# 随包产物必须与构建产物成对（test_paths.py 断言文件集合相等）。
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

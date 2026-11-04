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

echo "==> ALL CHECKS PASSED"

#!/usr/bin/env bash
# 本地质量门禁：一条命令 = CI 的 check job（.github/workflows/ci.yml）。
# 用法：bash scripts/check.sh
#
# 为什么不写 `uv run --frozen`：本地开发时你可能刚改完 pyproject.toml，
# 希望 uv 顺手把 lock 更新掉；CI 里才强制 --frozen 保证可复现。
set -e
cd "$(dirname "$0")/.."

echo "==> ruff check"
uv run ruff check src tests

echo "==> ruff format --check"
uv run ruff format --check src tests

echo "==> mypy"
uv run mypy src tests

echo "==> pytest + coverage gate"
uv run pytest --cov

echo "==> ALL CHECKS PASSED"

#!/usr/bin/env bash
# 本地质量门禁：一条命令 = 未来 CI（W3-D5）的一条命令。
# 用法：bash scripts/check.sh
set -e
cd "$(dirname "$0")/.."

echo "==> ruff check"
uv run ruff check src tests

echo "==> mypy"
uv run mypy src tests

echo "==> pytest + coverage gate"
uv run pytest --cov

# D5 在这里补一行 `uv run ruff format --check src tests`：
# 现在加了会红（11 个文件待 format），等单独一个 `style:` 提交把它修掉再加。
echo "==> ALL CHECKS PASSED"

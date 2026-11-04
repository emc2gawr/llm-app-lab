#!/usr/bin/env bash
# 关键词检索冒烟（W5-M1）：迁移 → 入库落词频 → BM25 查询 → 幂等。
# 不检查 API 层（W5-M2 才把 BM25 接进 /v1/search 的 mode 参数）。
set -uo pipefail
cd "$(dirname "$0")/.."

UV="$HOME/.local/bin/uv"
[ -x "$UV" ] || UV="uv"
DOCKER="$(command -v docker || echo /usr/bin/docker)"

echo "[1/3] 准备数据库"
if [ -z "${DATABASE_URL:-}" ]; then
  if ! "$DOCKER" compose up -d postgres >/dev/null 2>&1; then
    echo "!! 起不来 postgres（提示：DOCKER_CONFIG=/tmp/empty docker compose up -d postgres）"
    exit 1
  fi
fi

echo "[2/3] 等数据库并迁移"
"$UV" run python scripts/db_wait.py || exit 1
"$UV" run alembic upgrade head || exit 1

echo "[3/3] 词频入库 + BM25 查询"
"$UV" run python scripts/lexical_smoke.py || exit 1

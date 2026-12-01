#!/usr/bin/env bash
# 真库冒烟：起 postgres → 迁移 → 用离线 HashEmbedder 索引 3 份真实文档 → 逐项断言。
# 用法: bash scripts/index_smoke.sh
# 用 hash embedder：没有 EMBEDDING_API_KEY 也要能验证向量真的进了 vector(1024) 列。
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

export PATH="$HOME/.local/bin:$PATH"
UV="$HOME/.local/bin/uv"
[ -x "$UV" ] || UV=uv
DOCKER="$(command -v docker || echo /usr/bin/docker)"

export DATABASE_URL="${DATABASE_URL:-postgresql+psycopg://llm:llm_dev_pw@127.0.0.1:5432/llm}"

echo "[1/4] 确保 postgres 在跑"
if ! "$DOCKER" compose ps postgres --status running --quiet 2>/dev/null | grep -q .; then
  "$DOCKER" compose up -d postgres || {
    echo "!! 起 postgres 失败，可试 DOCKER_CONFIG=/tmp/empty"
    exit 1
  }
fi

echo "[2/4] 等数据库可连接"
"$UV" run python scripts/db_wait.py || exit 1

echo "[3/4] 迁移到 head"
"$UV" run alembic upgrade head || exit 1

echo "[4/4] 索引 3 份真实文档并断言"
"$UV" run python scripts/index_smoke.py
status=$?
if [ "$status" -ne 0 ]; then
  echo "!! index smoke 失败"
  exit "$status"
fi
echo "INDEX SMOKE OK"

#!/usr/bin/env bash
# 数据库地基端到端验证：真起 postgres → 迁移（含幂等复跑）→ 真读写往返。
# 用法: bash scripts/db_smoke.sh（任一步失败即非 0 退出）
#
# WSL + Docker Desktop 上 credential helper 不可用时：
#   DOCKER_CONFIG=/tmp/empty bash scripts/db_smoke.sh

set -uo pipefail
cd "$(dirname "$0")/.."

UV="$HOME/.local/bin/uv"
[ -x "$UV" ] || UV="uv"
DOCKER="$(command -v docker || echo /usr/bin/docker)"

if [ -z "${DATABASE_URL:-}" ]; then
  echo "[1/6] 启动 postgres（docker compose）"
  if ! "$DOCKER" compose up -d postgres >/dev/null 2>&1; then
    echo "!! docker compose 起不来"
    echo "   如果报 credential helper / credsStore，试：DOCKER_CONFIG=/tmp/empty bash scripts/db_smoke.sh"
    exit 1
  fi
else
  echo "[1/6] DATABASE_URL 由外部提供，跳过 docker compose"
fi

echo "[2/6] 等待数据库就绪"
$UV run python scripts/db_wait.py || { echo "!! 数据库没就绪"; exit 1; }

echo "[3/6] alembic upgrade head"
$UV run alembic upgrade head || { echo "!! 迁移失败"; exit 1; }

echo "[4/6] 幂等性：再跑一次 upgrade（第二次必须不执行任何迁移）"
second=$($UV run alembic upgrade head 2>&1) || {
  printf '%s\n' "$second"
  echo "!! 第二次 upgrade 失败"
  exit 1
}
if printf '%s' "$second" | grep -q "Running upgrade"; then
  echo "!! 第二次 upgrade 又执行了迁移，说明迁移不是幂等的"
  exit 1
fi
echo "      第二次没有执行任何迁移（幂等 OK）"

echo "[5/6] 当前版本"
current=$($UV run alembic current 2>/dev/null | tr -d '\r')
echo "      $current"
# 断言只到「停在 head」，不写死版本号（否则每加一个迁移都要来改脚本）。
printf '%s' "$current" | grep -q "(head)" || {
  echo "!! 当前版本不在 head（当前：$current）"
  exit 1
}

echo "[6/6] 真实往返（写入 / 余弦检索 / 级联删除）"
$UV run python scripts/db_roundtrip.py || { echo "!! 往返验证失败"; exit 1; }

echo
echo "DB SMOKE OK"

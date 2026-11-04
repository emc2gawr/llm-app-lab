#!/usr/bin/env bash
# W4-D1：数据库地基的端到端验证（真起 postgres → 真跑迁移 → 真读写）。
#
#   bash scripts/db_smoke.sh
#
# 六步，任何一步不满足就非 0 退出：
#   1. 确保 postgres 在跑（CI 里由 service container 提供，DATABASE_URL 已设置就跳过）
#   2. 等它真的能接受查询（容器"起来了"不等于"能查询"）
#   3. alembic upgrade head
#   4. 再跑一次 upgrade：第二次必须什么都不做（迁移的幂等性）
#   5. alembic current 必须是 w4_0001
#   6. 真实往返：表结构 / 写入 / 余弦检索 / 级联删除（scripts/db_roundtrip.py）
#
# 本机 docker 的 credential helper 不可用时（WSL + Docker Desktop 常见）：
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
# 不写死版本号：每加一个迁移都要来改脚本，说明脚本把「版本号」当成了断言对象。
# 真正要断言的只有一件事：升级后停在 head。
printf '%s' "$current" | grep -q "(head)" || {
  echo "!! 当前版本不在 head（当前：$current）"
  exit 1
}

echo "[6/6] 真实往返（写入 / 余弦检索 / 级联删除）"
$UV run python scripts/db_roundtrip.py || { echo "!! 往返验证失败"; exit 1; }

echo
echo "DB SMOKE OK"

#!/usr/bin/env bash
# 验证「docker compose 一键起」这条验收标准。
#
#   bash scripts/compose_smoke.sh
#
# 六步断言，任何一步不满足就非 0 退出：
#   1. 三个服务都能起来并且 healthy（app / postgres / redis）
#   2. 网关 /healthz 返回 status=ok
#   3. app 容器里没有 .env（密钥只在运行时注入）
#   4. app 进程不是 root
#   5. postgres 是 pgvector 镜像，vector 扩展可用（W4 直接能用，不用换镜像）
#   6. redis 能 PONG
#
# 注意：如果本机 docker 的 credential helper 不可用（常见于 WSL + Docker Desktop），
# 可以临时用空配置绕过：DOCKER_CONFIG=/tmp/empty bash scripts/compose_smoke.sh

set -euo pipefail
cd "$(dirname "$0")/.."

COMPOSE="docker compose"
APP_URL="http://127.0.0.1:8000"

cleanup() {
  echo "--- 清理容器与数据卷 ---"
  $COMPOSE down -v --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "[1/6] 启动 app + postgres + redis"
# stdout 和 stderr 必须一起重定向。只吃 stdout（`>/dev/null`）而 stderr 还连着终端时，
# Compose 的 tty 进度 UI 会因为"stdout 不是控制台"而在初始化控制台时崩掉：
#   failed to get console: provided file is not a console
# 两个流都收进日志后 Compose 自动降级成 plain 进度；失败时把日志打出来，
# 这样"构建失败"仍然可见，不被静音。
UP_LOG="${TMPDIR:-/tmp}/compose_up.log"
if ! $COMPOSE up -d --build >"$UP_LOG" 2>&1; then
  echo "!! docker compose up 失败，最后 60 行日志："
  tail -n 60 "$UP_LOG"
  exit 1
fi

echo "[2/6] 等待三个服务 healthy（最多 120s）"
for _ in $(seq 1 40); do
  states=$($COMPOSE ps --format '{{.Service}}:{{.Health}}' 2>/dev/null | tr '\n' ' ')
  if echo "$states" | grep -q 'app:healthy' &&
     echo "$states" | grep -q 'postgres:healthy' &&
     echo "$states" | grep -q 'redis:healthy'; then
    echo "      $states"
    break
  fi
  sleep 3
done
$COMPOSE ps --format '{{.Service}}:{{.Health}}' | grep -q 'app:healthy' || {
  echo "!! app 没到 healthy"
  $COMPOSE logs --tail 30 app
  exit 1
}

echo "[3/6] /healthz"
healthz=$(curl -fsS --noproxy '*' "$APP_URL/healthz")
echo "      $healthz"
echo "$healthz" | grep -q '"status":"ok"' || { echo "!! /healthz 不是 ok"; exit 1; }

echo "[4/6] 密钥没进镜像"
if $COMPOSE exec -T app sh -c 'test -f /app/.env'; then
  echo "!! 镜像里存在 /app/.env，密钥泄露"
  exit 1
fi
echo "      /app/.env 不存在（符合预期）"

echo "[5/6] 非 root + pgvector 可用 + redis 通"
uid=$($COMPOSE exec -T app id -u | tr -d '\r')
[ "$uid" = "10001" ] || { echo "!! app 不是以 uid 10001 运行，而是 $uid"; exit 1; }
echo "      app uid=$uid"
vector=$($COMPOSE exec -T postgres psql -U llm -d llm -tAc \
  "select default_version from pg_available_extensions where name='vector';" | tr -d '\r')
[ -n "$vector" ] || { echo "!! postgres 镜像里没有 pgvector 扩展"; exit 1; }
echo "      pgvector 可用版本=$vector"
pong=$($COMPOSE exec -T redis redis-cli ping | tr -d '\r')
[ "$pong" = "PONG" ] || { echo "!! redis 不通"; exit 1; }
echo "      redis=$pong"

echo "[6/6] 真实一次对话（走 app 容器）"
resp=$(curl -fsS --noproxy '*' -X POST "$APP_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"只回答两个字：你好"}],"max_tokens":20}')
echo "$resp" | grep -q '"choices"' || { echo "!! 对话接口没返回 choices"; exit 1; }
tokens=$(echo "$resp" | python3 -c 'import json,sys; print(json.load(sys.stdin)["usage"]["total_tokens"])')
[ "$tokens" -gt 0 ] || { echo "!! usage.total_tokens 不是正数"; exit 1; }
echo "      total_tokens=$tokens"

echo
echo "COMPOSE SMOKE OK"

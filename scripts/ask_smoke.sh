#!/usr/bin/env bash
# /v1/ask 端到端冒烟：真库 + 真向量 + 真模型。
# 用法: bash scripts/ask_smoke.sh
#
# 会真实调用模型（计费）：需要 .env 里的 LLM_API_KEY / EMBEDDING_API_KEY，且库里已有真实向量；
# 不跑在 CI（CI 里的等价物是 tests/api/test_api_ask.py，全替身）。
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

UV="$HOME/.local/bin/uv"
[ -x "$UV" ] || UV="uv"
DOCKER="$(command -v docker || echo /usr/bin/docker)"
PORT="${ASK_PORT:-8103}"
URL="http://127.0.0.1:${PORT}"
LOG="${TMPDIR:-/tmp}/ask_smoke_uvicorn.log"

if [ -z "${DATABASE_URL:-}" ]; then
  echo "[1/3] 启动 postgres（compose）"
  "$DOCKER" compose up -d postgres >/dev/null 2>&1 || {
    echo "!! docker compose 起不来（可试 DOCKER_CONFIG=/tmp/empty）"
    exit 1
  }
fi
"$UV" run python scripts/db_wait.py >/dev/null 2>&1 || {
  echo "!! 数据库连不上"
  exit 1
}
"$UV" run alembic upgrade head >/dev/null 2>&1 || {
  echo "!! 迁移失败"
  exit 1
}

# 真 key 从 .env 读，不要在这里 export 假值。
echo "[2/3] 启动服务（127.0.0.1:${PORT}）"
"$UV" run uvicorn lab.api.main:create_app --factory --host 127.0.0.1 --port "$PORT" \
  >"$LOG" 2>&1 &
SERVER_PID=$!
cleanup() {
  kill "$SERVER_PID" 2>/dev/null
  wait "$SERVER_PID" 2>/dev/null
}
trap cleanup EXIT

ready=0
for _ in $(seq 1 40); do
  if curl -fsS --noproxy '*' "$URL/healthz" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 0.5
done
if [ "$ready" -ne 1 ]; then
  echo "!! 服务没起来，最后 40 行日志："
  tail -n 40 "$LOG"
  exit 1
fi

echo "[3/3] 调 /v1/ask"
TEST_BASE_URL="$URL" "$UV" run python scripts/ask_smoke.py

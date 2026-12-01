#!/usr/bin/env bash
# 多轮对话冒烟：起临时 uvicorn（真库 + 真模型），跑三轮后拆掉。
# 用法: bash scripts/multiturn_smoke.sh
#
# 会真实调用模型（计费）：前置 docker compose up -d postgres + alembic upgrade head，.env 里要有真 key。
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

UV="$HOME/.local/bin/uv"
[ -x "$UV" ] || UV="uv"
DOCKER="$(command -v docker || echo /usr/bin/docker)"
export DATABASE_URL="${DATABASE_URL:-postgresql+psycopg://llm:llm_dev_pw@127.0.0.1:5432/llm}"
PORT="${PORT:-8104}"
BASE="http://127.0.0.1:${PORT}"
LOG="$(mktemp -t multiturn-smoke-XXXX.log)"

cleanup() {
  if [ -n "${SERVER_PID:-}" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null
    wait "$SERVER_PID" 2>/dev/null
  fi
  rm -f "$LOG"
}
trap cleanup EXIT

echo "[1/5] 准备数据库"
if ! "$UV" run python scripts/db_wait.py >/dev/null 2>&1; then
  "$DOCKER" compose up -d postgres || {
    echo "!! 起 postgres 失败"
    exit 1
  }
  "$UV" run python scripts/db_wait.py || exit 1
fi
"$UV" run alembic upgrade head >/dev/null || {
  echo "!! 迁移失败"
  exit 1
}

echo "[2/5] 起临时服务（:$PORT）"
"$UV" run uvicorn lab.api.main:create_app --factory --host 127.0.0.1 --port "$PORT" \
  >"$LOG" 2>&1 &
SERVER_PID=$!

ready=0
for _ in $(seq 1 40); do
  if curl -fsS --noproxy '*' "$BASE/healthz" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 0.5
done
if [ "$ready" -ne 1 ]; then
  echo "!! 服务没起来，日志尾巴："
  tail -n 40 "$LOG"
  exit 1
fi

echo "[3/5] 三轮对话"
ASK_BASE_URL="$BASE" "$UV" run python scripts/multiturn_smoke.py || {
  echo "!! 冒烟失败"
  tail -n 40 "$LOG"
  exit 1
}

echo "[4/5] 关服务"
kill "$SERVER_PID" 2>/dev/null
wait "$SERVER_PID" 2>/dev/null
SERVER_PID=""

echo "[5/5] 完成"
echo "MULTITURN SMOKE SCRIPT OK"

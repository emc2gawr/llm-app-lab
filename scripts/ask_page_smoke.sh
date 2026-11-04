#!/usr/bin/env bash
# W5-M6 冒烟：问答卡片在页面上、/v1/ask 已注册、拒答路径不花生成费用。
#
# 为什么用 bm25 + 乱码问题：这条路径在「检索没有命中」时就拒答，
# 既不会调用生成模型（零 token、零费用），也不依赖库里有没有向量，
# 所以在离线 hash 环境下是确定性的。
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1

UV="${UV:-$HOME/.local/bin/uv}"
PORT="${W5_ASK_PORT:-8105}"
BASE="http://127.0.0.1:${PORT}"
export DATABASE_URL="${DATABASE_URL:-postgresql+psycopg://llm:llm_dev_pw@127.0.0.1:5432/llm}"
export EMBEDDING_PROVIDER="${EMBEDDING_PROVIDER:-hash}"
export LOG_LEVEL="${LOG_LEVEL:-WARNING}"

UVICORN_PID=""
cleanup() {
  if [ -n "$UVICORN_PID" ]; then
    kill "$UVICORN_PID" >/dev/null 2>&1 || true
    wait "$UVICORN_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

echo "[1/5] 等数据库并跑迁移"
if ! "$UV" run python scripts/db_wait.py; then
  echo "!! 数据库连不上（先 docker compose up -d postgres）"
  exit 1
fi
"$UV" run alembic upgrade head >/dev/null || { echo "!! alembic upgrade 失败"; exit 1; }

echo "[2/5] 起 uvicorn :${PORT}（EMBEDDING_PROVIDER=${EMBEDDING_PROVIDER}）"
"$UV" run uvicorn lab.api.main:create_app --factory --host 127.0.0.1 --port "$PORT" >/tmp/w5_ask_page.log 2>&1 &
UVICORN_PID=$!
ready=0
for _ in $(seq 1 40); do
  if curl --noproxy '*' -fsS "${BASE}/healthz" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 0.5
done
if [ "$ready" -ne 1 ]; then
  echo "!! 服务没起来，最后 20 行日志："
  tail -n 20 /tmp/w5_ask_page.log
  exit 1
fi

echo "[3/5] 页面结构（问答卡片仍然完整）"
PAGE="$(curl --noproxy '*' -fsS "${BASE}/")" || { echo "!! GET / 失败"; exit 1; }
for marker in '⑤ 检索与问答（RAG）' 'id="ask-question"' 'id="ask-run"' 'id="ask-new"' 'id="ask-answer"' 'id="ask-citations"' 'fetch("/v1/ask"' '查看同页上下文' '（拒答）'; do
  grep -qF "$marker" <<<"$PAGE" || {
    echo "!! 页面里缺少：$marker"
    exit 1
  }
done
echo "    页面 $(printf '%s' "$PAGE" | wc -c) 字节，问答标记齐全"

echo "[4/5] openapi 已注册 /v1/ask"
curl --noproxy '*' -fsS "${BASE}/openapi.json" | python3 -c '
import json, sys
paths = json.load(sys.stdin)["paths"]
assert "/v1/ask" in paths, sorted(paths)
print("    openapi 含 /v1/ask")
' || { echo "!! openapi 里没有 /v1/ask"; exit 1; }

echo "[5/5] 拒答路径（bm25 + 乱码问题，不花生成费用）"
BODY='{"question":"zzzzqqqqxxxx","mode":"bm25","top_k":3}'
RESP="$(curl --noproxy '*' -sS -X POST "${BASE}/v1/ask" -H 'Content-Type: application/json' -d "$BODY")" || {
  echo "!! POST /v1/ask 失败"
  exit 1
}
printf '%s' "$RESP" | python3 -c '
import json, sys
body = json.load(sys.stdin)
assert body["abstained"] is True, body
assert "没有命中" in (body["reason"] or ""), body.get("reason")
assert body["usage"]["total_tokens"] == 0, body.get("usage")
assert body["citations"] == [], body.get("citations")
assert body["session_id"], "拒答也要落库，否则会话轮次会断"
print("    拒答 OK · reason=" + str(body["reason"]) + " · session=" + str(body["session_id"])[:12])
' || { echo "!! 拒答路径断言失败"; exit 1; }

echo "W5 PAGE+ASK SMOKE OK"

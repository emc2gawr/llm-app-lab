#!/usr/bin/env bash
# W2 手工冒烟脚本：启动本地 uvicorn，依次验证 /healthz、非流式、SSE、结构化抽取。
# 用法：bash scripts/smoke_w2.sh
# 注意：会真实调用 DeepSeek，产生极少量 token 费用；需要项目根目录已有 .env。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

UV_BIN="${UV_BIN:-$(command -v uv || true)}"
if [[ -z "$UV_BIN" ]]; then
  UV_BIN="$HOME/.local/bin/uv"
fi

PORT="${PORT:-8765}"
BASE="http://127.0.0.1:${PORT}"
LOG="/tmp/llm-app-lab-smoke.log"
CHAT_JSON="/tmp/llm-app-lab-chat.json"
STREAM_SSE="/tmp/llm-app-lab-stream.sse"
EXTRACT_JSON="/tmp/llm-app-lab-extract.json"

cleanup() {
  if [[ -n "${SERVER_PID:-}" ]]; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

echo "[1/4] 启动 uvicorn :${PORT} ..."
"$UV_BIN" run uvicorn lab.api.main:app --host 127.0.0.1 --port "$PORT" >"$LOG" 2>&1 &
SERVER_PID=$!

for _ in {1..60}; do
  if curl -fsS --noproxy '*' "$BASE/healthz" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

echo "[2/4] GET /healthz"
curl -fsS --noproxy '*' "$BASE/healthz"
echo

echo "[3/4] POST /v1/chat/completions（非流式 + SSE）"
curl -fsS --noproxy '*' -X POST "$BASE/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"用一句话介绍你自己"}],"stream":false}' \
  >"$CHAT_JSON"
python3 - "$CHAT_JSON" <<'PY'
import json
import sys

body = json.load(open(sys.argv[1], encoding="utf-8"))
print("非流式:", body["choices"][0]["message"]["content"])
print("usage :", body["usage"])
PY

curl -fsSN --max-time 60 --noproxy '*' -X POST "$BASE/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"用一句话介绍你自己"}],"stream":true}' \
  >"$STREAM_SSE"
grep -m1 '^data: ' "$STREAM_SSE"
grep -qF 'data: [DONE]' "$STREAM_SSE"
echo "SSE    : OK（含 [DONE]）"

echo "[4/4] POST /v1/extract（结构化抽取）"
curl -fsS --noproxy '*' -X POST "$BASE/v1/extract" \
  -H 'Content-Type: application/json' \
  -d '{"text":"张三今年30岁，擅长Python和FastAPI。","schema":{"type":"object","properties":{"name":{"type":"string"},"age":{"type":"integer"},"skills":{"type":"array","items":{"type":"string"}}},"required":["name","age","skills"]}}' \
  >"$EXTRACT_JSON"
python3 - "$EXTRACT_JSON" <<'PY'
import json
import sys

body = json.load(open(sys.argv[1], encoding="utf-8"))
print("抽取结果:", body["data"])
print("usage   :", body["usage"])
PY

echo "SMOKE OK"

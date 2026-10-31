#!/usr/bin/env bash
# W3 手工冒烟脚本：启动本地 uvicorn，依次验证 /healthz、非流式、SSE、结构化抽取、
# Prometheus 指标、用量账本、JSON 日志字段。
# 用法：bash scripts/smoke_w3.sh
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
METRICS_TXT="/tmp/llm-app-lab-metrics.txt"
USAGE_JSON="/tmp/llm-app-lab-usage.json"
RESILIENCE_JSON="/tmp/llm-app-lab-resilience.json"

cleanup() {
  if [[ -n "${SERVER_PID:-}" ]]; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

# fail <消息>：断言失败时打印原因并以非 0 退出，避免"看起来跑完了其实没验证"。
fail() {
  echo "SMOKE FAILED: $*" >&2
  exit 1
}

echo "[1/6] 启动 uvicorn :${PORT} ..."
"$UV_BIN" run uvicorn lab.api.main:app --host 127.0.0.1 --port "$PORT" >"$LOG" 2>&1 &
SERVER_PID=$!

for _ in {1..60}; do
  if curl -fsS --noproxy '*' "$BASE/healthz" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done
curl -fsS --noproxy '*' "$BASE/healthz" >/dev/null 2>&1 || fail "uvicorn 起不来，见 $LOG"

echo "[2/6] GET /healthz（断言 version 与 pyproject 一致）"
curl -fsS --noproxy '*' "$BASE/healthz" >/tmp/llm-app-lab-health.json
python3 - <<'PY'
import json
import tomllib

body = json.load(open("/tmp/llm-app-lab-health.json", encoding="utf-8"))
with open("pyproject.toml", "rb") as f:
    expected = tomllib.load(f)["project"]["version"]
print("healthz:", body)
if body["status"] != "ok":
    raise SystemExit(f"status 不是 ok: {body['status']}")
if body["version"] != expected:
    raise SystemExit(f"版本不一致：健康检查 {body['version']} vs pyproject {expected}")
print(f"版本一致: {expected}")
PY

echo "[3/6] POST /v1/chat/completions（非流式 + SSE）"
curl -fsS --noproxy '*' -X POST "$BASE/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"用一句话介绍你自己"}],"stream":false}' \
  >"$CHAT_JSON"
python3 - "$CHAT_JSON" <<'PY'
import json
import sys

body = json.load(open(sys.argv[1], encoding="utf-8"))
content = body["choices"][0]["message"]["content"]
usage = body["usage"]
print("非流式:", content)
print("usage :", usage)
if not content.strip():
    raise SystemExit("非流式返回内容为空")
if usage["total_tokens"] <= 0:
    raise SystemExit(f"usage 不合法: {usage}")
if usage.get("cost_usd", 0) <= 0:
    raise SystemExit(f"usage.cost_usd 未计算: {usage}")
PY

curl -fsSN --max-time 60 --noproxy '*' -X POST "$BASE/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"用一句话介绍你自己"}],"stream":true}' \
  >"$STREAM_SSE"
grep -m1 '^data: ' "$STREAM_SSE"
grep -qF 'data: [DONE]' "$STREAM_SSE" || fail "SSE 缺少 [DONE] 终止帧"
echo "SSE    : OK（含 [DONE]）"

echo "[4/6] POST /v1/extract（结构化抽取）"
curl -fsS --noproxy '*' -X POST "$BASE/v1/extract" \
  -H 'Content-Type: application/json' \
  -d '{"text":"张三今年30岁，擅长Python和FastAPI。","schema":{"type":"object","properties":{"name":{"type":"string"},"age":{"type":"integer"},"skills":{"type":"array","items":{"type":"string"}}},"required":["name","age","skills"]}}' \
  >"$EXTRACT_JSON"
python3 - "$EXTRACT_JSON" <<'PY'
import json
import sys

body = json.load(open(sys.argv[1], encoding="utf-8"))
data = body["data"]
print("抽取结果:", data)
print("usage   :", body["usage"])
if data.get("name") in (None, ""):
    raise SystemExit(f"抽取缺 name 字段: {data}")
PY

echo "[5/6] GET /metrics + GET /admin/usage（可观测性）"
curl -fsS --noproxy '*' "$BASE/metrics" >"$METRICS_TXT"
grep -q 'llm_gateway_requests_total' "$METRICS_TXT" || fail "/metrics 缺 requests_total"
grep -q 'llm_gateway_request_duration_seconds_bucket' "$METRICS_TXT" || fail "/metrics 缺延迟直方图"
grep -q 'llm_gateway_in_flight_requests' "$METRICS_TXT" || fail "/metrics 缺 in_flight gauge"
grep -q 'path="/v1/chat/completions"' "$METRICS_TXT" || fail "/metrics 没统计到 chat 路径"
grep -q 'path="/metrics"' "$METRICS_TXT" && fail "/metrics 把自身也统计进去了"
grep -E '^llm_gateway_requests_total\{.*path="/v1/chat/completions".*\} [1-9]' "$METRICS_TXT" \
  >/dev/null || fail "chat 的 requests_total 计数不是正数"
grep -c '^# HELP' "$METRICS_TXT" | xargs -I{} echo "metrics: {} 个 HELP 头"
grep '^llm_gateway_requests_total{' "$METRICS_TXT" | head -4
grep '^llm_gateway_in_flight_requests' "$METRICS_TXT"

curl -fsS --noproxy '*' "$BASE/admin/usage" >"$USAGE_JSON"
python3 - "$USAGE_JSON" <<'PY'
import json
import sys

snap = json.load(open(sys.argv[1], encoding="utf-8"))
print("账本汇总:", {k: v for k, v in snap.items() if k != "recent"})
recent = snap.get("recent") or []
if not recent:
    raise SystemExit("/admin/usage 没有最近调用明细")
last = recent[0]
print("最近一条:", last)
if snap["total_tokens"] <= 0:
    raise SystemExit(f"账本 total_tokens 不是正数: {snap['total_tokens']}")
if snap["cost_usd"] <= 0:
    raise SystemExit(f"账本 cost_usd 不是正数: {snap['cost_usd']}")
for field in ("request_id", "route", "model", "provider", "prompt_tokens", "latency_ms"):
    if field not in last:
        raise SystemExit(f"账本明细缺字段 {field}: {last}")
PY

curl -fsS --noproxy '*' "$BASE/admin/resilience" >"$RESILIENCE_JSON"
python3 - "$RESILIENCE_JSON" <<'PY'
import json
import sys

snap = json.load(open(sys.argv[1], encoding="utf-8"))
breakers = snap.get("circuit_breakers")
concurrency = snap.get("concurrency") or {}
timeouts = snap.get("timeouts") or {}
print("熔断器:", breakers)
print("并发:", concurrency)
print("超时:", timeouts)
if not isinstance(breakers, dict):
    raise SystemExit(f"circuit_breakers 不是对象: {breakers}")
if concurrency.get("max_concurrency", 0) < 1:
    raise SystemExit(f"并发上限不合理: {concurrency}")
if "in_flight" not in concurrency:
    raise SystemExit("/admin/resilience 缺 in_flight")
if not timeouts.get("connect_s") or not timeouts.get("read_s"):
    raise SystemExit(f"/admin/resilience 缺超时配置: {timeouts}")
PY

echo "[6/6] JSON 日志字段（/tmp/llm-app-lab-smoke.log）"
python3 - "$LOG" <<'PY'
import json
import sys

path = sys.argv[1]
events: dict[str, int] = {}
bad = 0
first_access = first_usage = None
for raw in open(path, encoding="utf-8", errors="replace"):
    raw = raw.strip()
    if not raw.startswith("{"):
        continue
    try:
        rec = json.loads(raw)
    except json.JSONDecodeError:
        bad += 1
        continue
    event = rec.get("event", "-")
    events[event] = events.get(event, 0) + 1
    if event == "http_access" and first_access is None:
        first_access = rec
    if event == "llm_usage" and first_usage is None:
        first_usage = rec

print("事件计数:", events)
if bad:
    raise SystemExit(f"有 {bad} 行 JSON 解析失败，日志不是纯 JSON")
if not first_access:
    raise SystemExit("没有 event=http_access 的日志")
if not first_usage:
    raise SystemExit("没有 event=llm_usage 的日志")
for field in ("ts", "level", "logger", "message", "request_id", "method", "path", "status"):
    if field not in first_access:
        raise SystemExit(f"访问日志缺字段 {field}")
for field in ("request_id", "model", "provider", "prompt_tokens", "total_tokens", "cost_usd"):
    if field not in first_usage:
        raise SystemExit(f"用量日志缺字段 {field}")
print("访问日志示例:", json.dumps(first_access, ensure_ascii=False))
print("用量日志示例:", json.dumps(first_usage, ensure_ascii=False))
PY

echo "SMOKE OK（metrics / usage / resilience / json logs 全部通过）"

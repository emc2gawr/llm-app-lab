#!/usr/bin/env bash
# W4-D6 下半的页面冒烟：只验"页面本身 + 它调用的两个端点"。
#
# 为什么不复用 api_smoke.sh：api_smoke 管的是"上传 → 入库 → 检索"的数据链路（会写库、
# 花几十秒），这里管的是"页面上有没有那个入口、入口指向的端点是否活着"。
# 两者失败的含义完全不同，混在一起会让人排查错方向。
#
# 断言清单：
#   1) `/` 200，且第五个 tab / 面板 / 关键控件都在；
#   2) 五个 tab 一个不少（W2/W3 的四个演示 tab 不能被改坏）；
#   3) `/openapi.json` 里两个 RAG 端点已注册；
#   4) 页面调用的 `GET /v1/search` 真能返回 200 + 结构化字段（库里空也应返回空 hits）；
#   5) `q` 为空返回 422（前端有校验，但服务端也必须拦）。
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

UV="$HOME/.local/bin/uv"
[ -x "$UV" ] || UV="uv"
DOCKER="$(command -v docker || echo /usr/bin/docker)"
DATABASE_URL="${DATABASE_URL:-postgresql+psycopg://llm:llm_dev_pw@127.0.0.1:5432/llm}"
export DATABASE_URL
PORT="${SMOKE_PORT:-8101}"
BASE="http://127.0.0.1:$PORT"
TMP="$(mktemp -d)"
LOG="$TMP/uvicorn.log"
PID=""

cleanup() {
  if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
    kill "$PID" 2>/dev/null
    wait "$PID" 2>/dev/null
  fi
  rm -rf "$TMP"
}
trap cleanup EXIT

echo "[1/5] 准备数据库"
"$UV" run python scripts/db_wait.py || {
  "$DOCKER" compose up -d postgres || true
  "$UV" run python scripts/db_wait.py || {
    echo "!! 连不上数据库（试 DOCKER_CONFIG=/tmp/empty）"
    exit 1
  }
}
"$UV" run alembic upgrade head >/dev/null || {
  echo "!! alembic upgrade 失败"
  exit 1
}

echo "[2/5] 启动 uvicorn（EMBEDDING_PROVIDER=hash，端口 $PORT）"
EMBEDDING_PROVIDER=hash "$UV" run uvicorn lab.api.main:create_app --factory \
  --host 127.0.0.1 --port "$PORT" >"$LOG" 2>&1 &
PID=$!

ready=0
for _ in $(seq 1 40); do
  if curl -fsS --noproxy '*' "$BASE/healthz" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 0.5
done
if [ "$ready" != "1" ]; then
  echo "!! uvicorn 没起来，最后 40 行日志："
  tail -n 40 "$LOG"
  exit 1
fi

echo "[3/5] 页面结构断言"
PAGE="$(curl -fsS --noproxy '*' "$BASE/")" || {
  echo "!! / 返回非 200"
  exit 1
}
SIZE=$(printf '%s' "$PAGE" | wc -c | tr -d ' ')
echo "    页面大小 ${SIZE}B"
# 数 data-tab=" 而不是 class="tab：后者会把 <nav class="tabs"> 也算进去
TABS=$(printf '%s' "$PAGE" | grep -o 'data-tab="' | wc -l | tr -d ' ')
echo "    tab 数量 $TABS（期望 5）"
[ "$TABS" = "5" ] || { echo "!! tab 数量不对"; exit 1; }
for marker in 'data-tab="rag"' 'id="panel-rag"' 'id="rag-file"' 'id="rag-upload"' 'id="rag-search"' 'id="rag-topk"' 'id="rag-hits"' 'accept=".pdf' 'fetch("/v1/documents"' 'fetch("/v1/search'; do
  # 用 here-string 而不是 printf|grep -q：`grep -q` 命中就退出，
  # 大页面下 printf 会拿到 SIGPIPE，管道整体被判失败（set -o pipefail），
  # 于是"命中"反而走进失败分支。
  grep -qF "$marker" <<<"$PAGE" || {
    echo "!! 页面里缺少：$marker"
    exit 1
  }
done
echo "    ok（五个 tab + 检索调试控件 + 两个端点调用都在）"

echo "[4/5] openapi + 检索端点"
"$UV" run python - "$BASE" <<'PY' || exit 1
import json
import sys
import urllib.error
import urllib.request

base = sys.argv[1]


def get(path: str) -> tuple[int, bytes]:
    request = urllib.request.Request(base + path, headers={"Accept": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=20) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


status, body = get("/openapi.json")
assert status == 200, f"openapi.json 期望 200，实际 {status}"
paths = json.loads(body)["paths"]
for path in ("/v1/documents", "/v1/search"):
    assert path in paths, f"openapi 里缺少 {path}"
print("    openapi 已注册 /v1/documents 与 /v1/search")

status, body = get("/v1/search?q=%E5%90%91%E9%87%8F%E6%A3%80%E7%B4%A2&top_k=3")
assert status == 200, f"/v1/search 期望 200，实际 {status}：{body[:200]!r}"
payload = json.loads(body)
for key in ("query", "top_k", "model", "provider", "dim", "took_ms", "hits"):
    assert key in payload, f"响应里缺少字段 {key}"
assert payload["provider"] == "hash", payload["provider"]
assert payload["top_k"] == 3, payload["top_k"]
assert isinstance(payload["hits"], list), type(payload["hits"])
print(f"    检索 200：provider={payload['provider']} dim={payload['dim']} hits={len(payload['hits'])}")

status, _ = get("/v1/search?q=")
assert status == 422, f"空 q 期望 422，实际 {status}"
print("    空 q 被拦成 422")
PY

echo "[5/5] 页面引用的静态资源不依赖外网"
if grep -qE '<script src=|<link rel="stylesheet"' <<<"$PAGE"; then
  echo "!! 页面引入了外部脚本/样式，离线与 CSP 都会出问题"
  exit 1
fi
echo "    ok（无外部 <script src> / <link stylesheet>）"

echo
echo "PAGE SMOKE OK"

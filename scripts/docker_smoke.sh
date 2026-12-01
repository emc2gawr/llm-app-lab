#!/usr/bin/env bash
# 验证「单镜像 + 数据卷」这条部署路径真的能跑，而不只是「镜像构建成功」。
#
#   bash scripts/docker_smoke.sh          # 构建 + 起容器 + 断言
#   SKIP_BUILD=1 bash scripts/docker_smoke.sh   # 复用已有镜像，只跑断言
#   PORT=18080 bash scripts/docker_smoke.sh     # 换映射端口（默认 18080，避开 8000 上的开发进程）
#   WITH_DB=1 bash scripts/docker_smoke.sh      # 额外起一个 pgvector，验「入口脚本自动迁移」这条路径
#
# 为什么要有这个脚本：`docker build` 成功只证明能编译，不证明能**用**。实测踩到过两个坑，
# 都只有真正起容器才看得见：
#   1. 数据目录落在 /app/.local（HOME=/app，属主 root）→ 改任何配置都 500；
#   2. VITE_BASE 写错 → index.html 里的 `/assets/...` 在 `/app/` 下 404，浏览器白屏。
# 断言按"用户能看见的行为"排：健康 → 两个入口能打开 → 入口引用的产物都能取到 →
# 鉴权 → 写配置成功 → 重启后还在 → 镜像里没有密钥、进程不是 root。
#
# 退出码：任何一条不满足即非 0，方便直接挂进 CI。

set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE="${IMAGE:-llm-app-lab:smoke}"
CONTAINER="${CONTAINER:-llm-app-smoke}"
VOLUME="${VOLUME:-llm-app-smoke-data}"
PORT="${PORT:-18080}"
TOKEN="${TOKEN:-smoke-token}"
BASE="http://127.0.0.1:${PORT}"
# 数据库相关容器/网络的名字分开取：WITH_DB=1 时它们和 app 一起起，
# 名字不复用 app 的，清理时不用猜哪个是哪个。
WITH_DB="${WITH_DB:-0}"
DB_NAME="${CONTAINER}-pg"
DB_VOL="${VOLUME}-pgdata"
NET="${CONTAINER}-net"

fail() { echo "!! $*" >&2; exit 1; }
cleanup() {
  echo "--- 清理容器（保留 app 卷，便于失败后回来查看） ---"
  docker rm -f "$CONTAINER" "$DB_NAME" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# 取一个 URL 的 "状态码 字节数 Content-Type"，并断言某种期望
probe() { # probe <url> <期望状态码> [期望最小字节数] [期望 content-type 片段]
  local url=$1 want=$2 min=${3:-0} ctype=${4:-}
  local out code size ctype_got
  out=$(curl -s -o /tmp/docker_smoke_body -w '%{http_code} %{size_download} %{content_type}' "$url") || fail "curl 失败：$url"
  read -r code size ctype_got <<<"$out"
  [ "$code" = "$want" ] || fail "$url 期望 $want，实际 $code"
  [ "$size" -ge "$min" ] || fail "$url 返回 $size 字节，少于期望的 $min（是不是 404 页面/空产物？）"
  if [ -n "$ctype" ] && [[ "$ctype_got" != *"$ctype"* ]]; then
    fail "$url 的 Content-Type 是 $ctype_got，期望包含 $ctype"
  fi
  echo "     $code  ${size}B  $ctype_got  $url"
}

# 入口页里引用的 js/css 必须都能取到 —— 这条专门抓 VITE_BASE 写错的回归。
# 两种写法都要认：主产物是绝对路径（`/app/assets/...`，由 VITE_BASE=/app/ 决定），
# 控制台是相对路径（`assets/...`，独立 vite 配置用 base 相对）。只按绝对路径解析会把
# 相对引用拼成 "http://host:18080assets/..."，那是一条永不失败的假断言。
check_assets() { # check_assets <入口页路径>
  local entry=$1 n=0 ref url
  local dir="${entry%/*}/"          # /console/ -> /console/
  curl -s "${BASE}${entry}" > /tmp/docker_smoke_index
  while read -r ref; do
    [ -n "$ref" ] || continue
    case "$ref" in
      http*) url=$ref ;;
      /*)    url="${BASE}${ref}" ;;
      *)     url="${BASE}${dir}${ref}" ;;
    esac
    n=$((n + 1))
    probe "$url" 200 1 "" >/dev/null || fail "入口 $entry 引用的 $ref 取不到"
  done < <(grep -oE '(src|href)="[^"]+\.(js|css)"' /tmp/docker_smoke_index | cut -d'"' -f2)
  [ "$n" -gt 0 ] || fail "入口 $entry 里没找到任何 js/css 引用（产物没被组装进去？）"
  echo "     $entry 引用的 $n 个产物全部可取"
}

echo "[1/7] 构建镜像 $IMAGE"
if [ "${SKIP_BUILD:-0}" = "1" ]; then
  echo "     SKIP_BUILD=1，跳过构建"
else
  docker build -t "$IMAGE" . >"${TMPDIR:-/tmp}/docker_smoke_build.log" 2>&1 \
    || { echo "!! 构建失败，最后 40 行："; tail -n 40 "${TMPDIR:-/tmp}/docker_smoke_build.log"; exit 1; }
fi

echo "[2/7] 起容器（命名卷 $VOLUME → /app/data）"
docker rm -f "$CONTAINER" "$DB_NAME" >/dev/null 2>&1 || true
RUN_ARGS=(-d --name "$CONTAINER" -p "${PORT}:8000" -v "${VOLUME}:/app/data" -e API_TOKEN="$TOKEN")
if [ "$WITH_DB" = "1" ]; then
  echo "     WITH_DB=1：另起一个 pgvector（不占 5432，走容器网络）"
  docker network create "$NET" >/dev/null 2>&1 || true
  docker volume rm "$DB_VOL" >/dev/null 2>&1 || true   # 每次都是全新库，才验得出迁移
  docker run -d --name "$DB_NAME" --network "$NET" -v "$DB_VOL:/var/lib/postgresql/data" \
    -e POSTGRES_USER=llm -e POSTGRES_PASSWORD=llm_dev_pw -e POSTGRES_DB=llm \
    pgvector/pgvector:pg16 >/dev/null
  for _ in $(seq 1 40); do
    docker exec "$DB_NAME" pg_isready -U llm -d llm >/dev/null 2>&1 && break
    sleep 1
  done
  docker exec "$DB_NAME" pg_isready -U llm -d llm >/dev/null \
    || { docker logs "$DB_NAME" 2>&1 | tail -20; fail "postgres 40s 内没就绪"; }
  RUN_ARGS+=(--network "$NET" -e DATABASE_URL="postgresql+psycopg://llm:llm_dev_pw@${DB_NAME}:5432/llm")
fi
docker run "${RUN_ARGS[@]}" "$IMAGE" >/dev/null
for _ in $(seq 1 30); do
  if curl -sf "${BASE}/healthz" >/dev/null 2>&1; then break; fi
  sleep 1
done
curl -sf "${BASE}/healthz" >/dev/null || { docker logs "$CONTAINER" 2>&1 | tail -20; fail "容器 30s 内没起来"; }

echo "[3/7] 健康检查与两个入口"
curl -s "${BASE}/healthz" > /tmp/docker_smoke_health || fail "/healthz 请求失败"
grep -q '"status":"ok"' /tmp/docker_smoke_health || fail "/healthz 不是 status=ok"
probe "${BASE}/healthz" 200 10 "json"
probe "${BASE}/app/" 200 500 "text/html"
probe "${BASE}/console/" 200 500 "text/html"
# 根路径必须跳 /app/，否则新用户打开 127.0.0.1:8000 看到的是 404
location=$(curl -s -o /dev/null -w '%{redirect_url}' "${BASE}/") || fail "访问 / 失败"
[ "${location%/}" = "${BASE}/app" ] || fail "/ 应跳到 /app/，实际跳到 $location"
echo "     / -> $location"

echo "[4/7] 入口引用的前端产物"
check_assets "/app/"
check_assets "/console/"

echo "[5/7] 鉴权（X-API-Token）"
code=$(curl -s -o /dev/null -w '%{http_code}' "${BASE}/v1/models")
[ "$code" = "401" ] || fail "不带 token 访问 /v1/models 应 401，实际 $code"
code=$(curl -s -o /dev/null -w '%{http_code}' -H "X-API-Token: $TOKEN" "${BASE}/v1/models")
[ "$code" = "200" ] || fail "带 token 访问 /v1/models 应 200，实际 $code"
echo "     无 token 401 / 有 token 200"

echo "[6/7] 写配置（这条曾经因为数据目录不可写而 500）"
code=$(curl -s -o /tmp/docker_smoke_put -w '%{http_code}' -X PUT \
  -H "X-API-Token: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"path":"/tmp"}' "${BASE}/admin/settings/working-directory")
[ "$code" = "200" ] || { cat /tmp/docker_smoke_put; docker logs "$CONTAINER" 2>&1 | tail -20; fail "PUT working-directory 应 200，实际 $code"; }
docker exec "$CONTAINER" sh -c 'test -s /app/data/settings.json' || fail "配置没落到卷里（$VOLUME:/app/data 上找不到 settings.json）"

echo "[7/7] 重启后配置还在，且镜像里没有密钥、进程非 root"
docker restart "$CONTAINER" >/dev/null
for _ in $(seq 1 30); do curl -sf "${BASE}/healthz" >/dev/null 2>&1 && break; sleep 1; done
curl -s -H "X-API-Token: $TOKEN" "${BASE}/admin/settings" | grep -q '"/tmp"' \
  || fail "重启后 working_directory 丢了（卷没起作用）"
docker exec "$CONTAINER" sh -c 'test ! -e /app/.env' || fail "镜像里有 /app/.env（密钥被打进镜像了）"
docker exec "$CONTAINER" sh -c 'test ! -e /app/data/providers.json' || fail "镜像里预置了 providers.json（密钥不该进镜像）"
[ "$(docker exec "$CONTAINER" id -u)" != "0" ] || fail "容器进程是 root"

if [ "$WITH_DB" = "1" ]; then
  echo
  echo "[7b] 数据库路径：入口脚本应先迁移，会话接口才可用"
  # 这条断言覆盖一个真实踩过的坑：镜像 CMD 直接跑 uvicorn，绕过了 lab serve 的迁移步骤，
  # 于是全新库里没有 chat_conversations 表 —— /healthz 200，话题列表 500。
  # 先把日志收进变量再 grep：`docker logs | grep -q` 在 `set -o pipefail` 下会假失败 ——
  # grep 命中第一行就关管道，docker logs 吃 SIGPIPE 退 141，整条管道判成失败。
  logs=$(docker logs "$CONTAINER" 2>&1 || true)
  grep -qE "数据库已迁移到|数据库已是最新" <<<"$logs" \
    || { tail -n 20 <<<"$logs"; fail "入口脚本没跑迁移（日志里没有 entrypoint 行）"; }
  head_rev=$(docker exec "$DB_NAME" psql -U llm -d llm -tAc 'select version_num from alembic_version' 2>/dev/null | tr -d '[:space:]')
  [ -n "$head_rev" ] || fail "alembic_version 是空的（迁移没落库）"
  tables=$(docker exec "$DB_NAME" psql -U llm -d llm -tAc "select count(*) from information_schema.tables where table_name like 'chat\_%'" | tr -d '[:space:]')
  [ "${tables:-0}" -ge 2 ] || fail "迁移后 chat_* 表只有 ${tables:-0} 个"
  code=$(curl -s -o /tmp/docker_smoke_conv -w '%{http_code}' -H "X-API-Token: $TOKEN" "${BASE}/v1/chat/conversations")
  [ "$code" = "200" ] || { head -c 300 /tmp/docker_smoke_conv; fail "/v1/chat/conversations 应 200，实际 $code（迁移没生效？）"; }
  echo "     head=$head_rev，chat_* 表 $tables 个，/v1/chat/conversations 200"
fi

echo
echo "== Docker 单镜像验收全部通过 =="

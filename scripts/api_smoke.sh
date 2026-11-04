#!/usr/bin/env bash
# W4-D6 上半端到端冒烟：真数据库 + 真 uvicorn + 真 HTTP，embedding 用离线 hash 实现。
#
# 为什么用 `EMBEDDING_PROVIDER=hash` 而不是真调通义：
# 冒烟要在 CI / 无 key 环境里也能跑；hash embedder 的向量没有语义，但"上传 → 解析 →
# 切片 → 写库 → 查询 → 排序 → 返回"整条链路的接线错误全能测出来。
# 真实语义质量由 M6 报告里的语料实验和 W6 评测集负责，不靠冒烟。
#
# 断言清单：
#   1) /healthz 200 且 status=ok；
#   2) 首次上传 = 201 + created=true + chunk_count>0；
#   3) 同一份文件再传 = 200 + created=false（幂等）；
#   4) 检索返回 hits 非空，字段齐全，score == 1 - distance；
#   5) 库里既有切片也有向量（不是空文档混过去）。
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

UV="$HOME/.local/bin/uv"
[ -x "$UV" ] || UV="uv"
DOCKER="$(command -v docker || echo /usr/bin/docker)"
DATABASE_URL="${DATABASE_URL:-postgresql+psycopg://llm:llm_dev_pw@127.0.0.1:5432/llm}"
export DATABASE_URL
PORT="${SMOKE_PORT:-8100}"
BASE="http://127.0.0.1:$PORT"
CORPUS="${CORPUS_DIR:-/mnt/e/learn/_corpus}"
SRC_FILE="${SMOKE_FILE:-$CORPUS/pdf/en/arxiv-2004.04906-dense-passage-retrieval.pdf}"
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

echo "[1/6] 准备数据库"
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
if [ ! -f "$SRC_FILE" ]; then
  SRC_FILE="$(find "$CORPUS" -name '*.pdf' 2>/dev/null | head -n 1)"
fi
if [ ! -f "$SRC_FILE" ]; then
  echo "!! 找不到用于冒烟的 PDF（可用 SMOKE_FILE=... 指定）"
  exit 1
fi
echo "    样本：$SRC_FILE"
# 清掉上一次冒烟留下的记录，让"首次上传"一定是 201。
# 只按文件名删是不够的：M6 的全语料入库用的是语料原始文件名，同一份文件已经在库里，
# 上传时 content_hash 命中会走 skipped 分支返回 200。所以按内容哈希一起删。
SRC_HASH="$(sha256sum "$SRC_FILE" | cut -d' ' -f1)"
export SRC_HASH
"$UV" run python - <<'PY' || exit 1
import asyncio
import os

from sqlalchemy import delete, or_

from lab.db.models import Document
from lab.db.session import dispose_engine, get_sessionmaker


async def main() -> None:
    async with get_sessionmaker()() as session:
        await session.execute(
            delete(Document).where(
                or_(
                    Document.filename.like("%smoke-rag.pdf"),
                    Document.content_hash == os.environ["SRC_HASH"],
                )
            )
        )
        await session.commit()
    await dispose_engine()


asyncio.run(main())
PY

echo "[2/6] 启动 uvicorn（EMBEDDING_PROVIDER=hash，端口 $PORT）"
EMBEDDING_PROVIDER=hash RERANK_ENABLED=false \
  "$UV" run uvicorn lab.api.main:create_app --factory \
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
if [ "$ready" -ne 1 ]; then
  echo "!! uvicorn 没起来，日志："
  tail -n 40 "$LOG"
  exit 1
fi
curl -fsS --noproxy '*' "$BASE/healthz" | grep -q '"status":"ok"' || {
  echo "!! /healthz 不是 ok"
  exit 1
}

echo "[3/6] 首次上传（期望 201 + created=true）"
curl -sS --noproxy '*' -o "$TMP/upload.json" -w '%{http_code}' \
  -F "file=@$SRC_FILE;filename=smoke-rag.pdf;type=application/pdf" \
  "$BASE/v1/documents" >"$TMP/upload.code"
echo "    HTTP $(cat "$TMP/upload.code")"
"$UV" run python - "$TMP/upload.code" "$TMP/upload.json" <<'PY' || exit 1
import json
import sys

code = int(open(sys.argv[1]).read().strip())
body = json.loads(open(sys.argv[2]).read())
assert code == 201, f"首次上传应返回 201，实际 {code}：{body}"
assert body["created"] is True, body
assert body["status"] == "indexed", body
assert body["chunk_count"] > 0, body
assert body["page_count"] > 0, body
assert body["document_id"], body
print(f"    文档 {body['document_id'][:8]}… 页 {body['page_count']} 切片 {body['chunk_count']}")
PY

echo "[4/6] 重复上传（期望 200 + created=false）"
curl -sS --noproxy '*' -o "$TMP/dup.json" -w '%{http_code}' \
  -F "file=@$SRC_FILE;filename=smoke-rag.pdf;type=application/pdf" \
  "$BASE/v1/documents" >"$TMP/dup.code"
echo "    HTTP $(cat "$TMP/dup.code")"
"$UV" run python - "$TMP/dup.code" "$TMP/dup.json" <<'PY' || exit 1
import json
import sys

code = int(open(sys.argv[1]).read().strip())
body = json.loads(open(sys.argv[2]).read())
assert code == 200, f"重复上传应返回 200，实际 {code}：{body}"
assert body["created"] is False, body
assert body["status"] == "skipped", body
assert body["chunk_count"] == 0, body
print("    幂等跳过 OK")
PY

echo "[5/6] 检索 · 纯向量模式（期望 hits 非空且字段齐全）"
curl -sS --noproxy '*' -o "$TMP/search.json" -w '%{http_code}' \
  --get --data-urlencode 'q=dense passage retrieval' --data 'top_k=3' --data 'mode=vector' \
  "$BASE/v1/search" >"$TMP/search.code"
echo "    HTTP $(cat "$TMP/search.code")"
"$UV" run python - "$TMP/search.code" "$TMP/search.json" <<'PY' || exit 1
import json
import sys

code = int(open(sys.argv[1]).read().strip())
body = json.loads(open(sys.argv[2]).read())
assert code == 200, f"检索应返回 200，实际 {code}：{body}"
assert body["dim"] == 1024, body
assert body["provider"] == "hash", body
hits = body["hits"]
assert hits, f"检索没有命中：{body}"
for hit in hits:
    for key in ("chunk_id", "document_id", "filename", "page", "kind", "content"):
        assert key in hit, f"命中缺字段 {key}：{hit}"
    assert hit["page"] >= 1, hit
    assert hit["kind"] in {"text", "table", "notes"}, hit
    assert 0.0 <= hit["distance"] <= 2.0, hit
    assert abs(hit["score"] - (1.0 - hit["distance"])) < 1e-9, hit
print(f"    命中 {len(hits)} 条，首条 page={hits[0]['page']} distance={hits[0]['distance']:.4f}")
PY

echo "[5b/6] 检索 · 混合模式与纯 BM25（W5）"
curl -sS --noproxy '*' -o "$TMP/search_hybrid.json" -w '%{http_code}' \
  --get --data-urlencode 'q=dense passage retrieval' --data 'top_k=3' --data 'mode=hybrid' \
  "$BASE/v1/search" >"$TMP/search_hybrid.code"
echo "    HTTP $(cat "$TMP/search_hybrid.code")"
"$UV" run python - "$TMP/search_hybrid.code" "$TMP/search_hybrid.json" <<'PY' || exit 1
import json
import sys

code = int(open(sys.argv[1]).read().strip())
body = json.loads(open(sys.argv[2]).read())
assert code == 200, f"混合检索应返回 200，实际 {code}：{body}"
assert body["mode"] == "hybrid", body
hits = body["hits"]
assert hits, f"混合检索没有命中：{body}"
for hit in hits:
    assert hit["matched_by"] in {"vector", "bm25", "both"}, hit
    assert hit["score"] > 0, hit
    if hit["matched_by"] == "bm25":
        assert hit["distance"] is None, hit
print("    混合命中 " + str(len(hits)) + " 条，来源=" + ",".join(sorted({h["matched_by"] for h in hits})))
# 冒烟里 RERANK_ENABLED=false，必须看到降级事实而不是报错
assert body["rerank"] is not None, "响应里应该有 rerank 元信息"
assert body["rerank"]["applied"] is False, body["rerank"]
print("    精排降级：" + str(body["rerank"]["reason"]))
PY

curl -sS --noproxy '*' -o "$TMP/search_bm25.json" -w '%{http_code}' \
  --get --data-urlencode 'q=dense passage retrieval' --data 'top_k=3' --data 'mode=bm25' \
  "$BASE/v1/search" >"$TMP/search_bm25.code"
"$UV" run python - "$TMP/search_bm25.code" "$TMP/search_bm25.json" <<'PY' || exit 1
import json
import sys

code = int(open(sys.argv[1]).read().strip())
body = json.loads(open(sys.argv[2]).read())
assert code == 200, f"BM25 检索应返回 200，实际 {code}：{body}"
assert body["mode"] == "bm25", body
assert body["dim"] == 0, body
print("    BM25 命中 " + str(len(body["hits"])) + " 条（dim=0，未跑 embedding）")
PY

echo "[6/6] 校验库里确实有向量"
"$UV" run python - <<'PY' || exit 1
import asyncio

from sqlalchemy import func, select

from lab.db.models import Chunk, Document
from lab.db.session import dispose_engine, get_sessionmaker


async def main() -> None:
    async with get_sessionmaker()() as session:
        total = await session.scalar(select(func.count()).select_from(Chunk))
        empty = await session.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.embedding.is_(None))
        )
        docs = await session.scalar(select(func.count()).select_from(Document))
    await dispose_engine()
    assert total and total > 0, "库里没有切片"
    assert empty == 0, f"有 {empty} 条切片没有向量"
    print(f"    document={docs} chunk={total} 空向量=0")


asyncio.run(main())
PY

echo "API SMOKE OK"

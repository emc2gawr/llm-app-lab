#!/bin/sh
# 容器入口：先迁移再启动。镜像 CMD 直接跑 uvicorn，绕开了 `lab serve` 的建库/迁移，
# 新库会缺表（会话接口 500）。这里复用同一个 upgrade_to_head（幂等）。
# 跳过条件：未配置 DATABASE_URL，或 SKIP_MIGRATIONS=1。
set -u

if [ -n "${DATABASE_URL:-}" ] && [ "${SKIP_MIGRATIONS:-0}" != "1" ]; then
  python - <<'MIGRATE'
import sys
import time

from lab import paths
from lab.app.migrations import upgrade_to_head

# 外部库可能比容器晚就绪：最多重试 10 次，每次退 1 秒。
for attempt in range(1, 11):
    result = upgrade_to_head(migrations=paths.migrations_dir())
    if result.ok:
        if result.already_current:
            print(f"[entrypoint] 数据库已是最新（head={result.head}）", flush=True)
        else:
            print(f"[entrypoint] 数据库已迁移到 head={result.head}", flush=True)
        sys.exit(0)
    print(f"[entrypoint] 迁移第 {attempt} 次失败：{result.message}", flush=True)
    if attempt < 10:
        time.sleep(1)

# 迁移失败也放行：不配数据库是合法运行方式，/healthz 会报 db 状态。
print("[entrypoint] 10 次重试后仍未迁移成功，继续启动；需要数据库的功能会报错", flush=True)
MIGRATE
fi

exec "$@"

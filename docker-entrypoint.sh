#!/bin/sh
# 容器入口：先补一次数据库迁移，再把主进程交出去。
#
# 为什么需要它：镜像的 CMD 直接跑 `uvicorn lab.api.main:create_app`，而建库/迁移
# 是 `lab serve` 干的活（`_prepare_database` + `_run_migrations`）。绕开 `lab serve`
# 之后，一个全新的数据库里连 `chat_conversations` 表都没有 —— /healthz 是 200，
# 但打开对话页的话题列表就是 500（实测：relation "chat_conversations" does not exist）。
# 容器里又不能直接改跑 `lab serve`：它还会去起 compose 里的 pg/redis，而容器里没有 docker。
#
# 所以这里调用和 `lab serve` 同一个函数（`lab.app.migrations.upgrade_to_head`），
# 保证两条路径的迁移逻辑只有一份。它是幂等的：已经是 head 就立刻返回。
#
# 开关：
#   DATABASE_URL 没配  -> 跳过（无数据库也能起，只是 DB 相关功能不可用）
#   SKIP_MIGRATIONS=1 -> 跳过（自己管迁移的编排场景）
set -u

if [ -n "${DATABASE_URL:-}" ] && [ "${SKIP_MIGRATIONS:-0}" != "1" ]; then
  python - <<'MIGRATE'
import sys
import time

from lab import paths
from lab.app.migrations import upgrade_to_head

# 最多重试 10 次：compose 用 depends_on 等 pg 健康，但 `docker run` 直接连外部库时
# 没有这个保证，pg 起来比 app 慢几秒很常见。连不上就退 1 秒再试，别一上来就 500。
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

# 迁移失败也放行启动：不配数据库是合法的运行方式。
# 让容器「起不来」比「DB 功能 500」更难排查（/healthz 会明确回 db 状态）。
print("[entrypoint] 10 次重试后仍未迁移成功，继续启动；需要数据库的功能会报错", flush=True)
MIGRATE
fi

exec "$@"

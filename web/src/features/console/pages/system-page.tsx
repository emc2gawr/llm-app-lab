import { ConsolePage } from "@/features/console/console-page"

/** 系统：版本、运行期配置与运维参数。P1 接 `/healthz`、`/admin/settings`、`/admin/resilience`。 */
export function SystemPage() {
  return (
    <ConsolePage title="系统" hint="P1 接入数据">
      P0 只做骨架。这一页是运维视角：后端版本与启动时间（`/healthz`）、当前生效的
      设置（`/admin/settings`）、熔断与重试参数（`/admin/resilience`）、数据目录与
      前端产物来源。只读展示，不在这一页做写入 —— 改配置走聊天页的设置弹窗。
    </ConsolePage>
  )
}

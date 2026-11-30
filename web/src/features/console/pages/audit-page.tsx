import { ConsolePage } from "@/features/console/console-page"

/** 审计：谁在什么时候改了什么。P1 接 `/admin/audit` 与 `/admin/audit/stats`。 */
export function AuditPage() {
  return (
    <ConsolePage title="审计" hint="P1 接入数据">
      P0 只做骨架。这一页记录**写操作**：渠道增删改、设置变更、MCP 服务器上下线，
      以及操作者来源（有 `API_TOKEN` 时是全量鉴权，所以这里的「谁」等于「一把钥匙」）。
      读接口 `/admin/audit` 与统计 `/admin/audit/stats` 现在就有。
    </ConsolePage>
  )
}

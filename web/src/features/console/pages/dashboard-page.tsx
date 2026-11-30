import { ConsolePage } from "@/features/console/console-page"

/** 仪表盘：整体健康度与用量的一屏总览。P1 从 `/admin/usage`、`/admin/audit/stats`、
 * `/metrics` 与 `/admin/resilience` 拉数据（这些接口现在就有，只差前端接线）。 */
export function DashboardPage() {
  return (
    <ConsolePage title="仪表盘" hint="P1 接入数据">
      P0 只做骨架。这一页回答的是「现在好不好」：请求量与错误率、平均延迟、
      今天的花费、以及每个渠道的可用状态。数据来源是现有的 `/admin/usage`、
      `/admin/audit/stats`、`/metrics` 和 `/admin/resilience`，不新增后端接口。
    </ConsolePage>
  )
}

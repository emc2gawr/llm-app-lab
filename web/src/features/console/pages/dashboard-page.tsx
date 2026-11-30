/**
 * 仪表盘：一屏回答「现在好不好」。
 *
 * ## 为什么这一页几乎没写新的展示代码
 *
 * 设置里已经有一整套用量面板（KPI 带 / 走势 / 明细表），数据源就是
 * `/admin/usage` + `/admin/resilience`。这里复用的是它们的**纯展示组件**
 * （`UsageKpiStrip` / `UsageCharts` / `UsageBalance`），只换了数据 hook ——
 * 因为原 hook 依赖聊天页的 `AppStateProvider`，控制台没有那个 Provider。
 *
 * 新写的只有 `HttpOverview` / `AuditOverview` 两块：它们各自接一个本仓此前
 * 没人用的接口（`/metrics`、`/admin/audit/stats`），没有现成组件可借。
 *
 * ## 顺序为什么是这样
 *
 * 由粗到细：读数（KPI 带）→ 怎么变的（走势）→ 系统坏在哪（HTTP 层 / 审计）。
 * 余额放最后：它是旁路信息，拉不到就不显示，不该占视线中心。
 */

import { RefreshCwIcon } from "lucide-react"

import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import { AuditOverview, HttpOverview } from "@/features/console/dashboard-blocks"
import { ConsolePage } from "@/features/console/console-page"
import { useDashboardData } from "@/features/console/use-dashboard-data"
import { UsageCharts } from "@/features/usage/usage-charts"
import { UsageKpiStrip } from "@/features/usage/usage-kpi-strip"
import { UsageBalance } from "@/features/usage/usage-tables"
import { formatUnixTime } from "@/lib/format"

/** 小节标题。没有边框：整页只有 `ConsolePage` 那张纸一档表面。 */
function SectionHead({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="mb-3 flex items-baseline justify-between gap-3">
      <h2 className="text-[13.5px] font-medium tracking-tight">{title}</h2>
      {hint === undefined ? null : (
        <p className="text-[11px] text-muted-foreground">{hint}</p>
      )}
    </div>
  )
}

export function DashboardPage() {
  const { state, refresh } = useDashboardData()
  const busy = state.phase === "loading"
  const fetchedAt = state.phase === "ready" ? state.fetchedAt : null

  return (
    <ConsolePage title="仪表盘" hint="进程内状态 · 重启归零">
      <div className="flex flex-col gap-7">
        <div className="flex items-start justify-between gap-4">
          <p className="min-w-0 text-xs leading-relaxed text-muted-foreground">
            本进程启动以来的累计调用与运行状态。持久化的用量账单在后续阶段接入，
            在那之前别把这些数字当账。
          </p>
          <div className="flex shrink-0 flex-col items-end gap-1">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={refresh}
              disabled={busy}
              className="h-7 px-2.5 text-[11px]"
            >
              <RefreshCwIcon className="size-3.5" aria-hidden="true" />
              刷新
            </Button>
            <p className="font-mono text-[11px] tabular-nums text-muted-foreground/60">
              {fetchedAt === null
                ? "尚未更新"
                : `更新于 ${formatUnixTime(Math.floor(fetchedAt / 1000))}`}
            </p>
          </div>
        </div>

        <UsageKpiStrip state={state} />

        {state.phase === "loading" ? (
          <StateLoading rows={3} />
        ) : state.phase === "error" ? (
          <StateError error={state.error} onRetry={refresh} />
        ) : (
          <>
            <section className="min-w-0">
              <SectionHead title="调用走势" hint="最近 200 次调用" />
              <UsageCharts usage={state.data.usage} />
            </section>

            <div className="grid min-w-0 gap-7 lg:grid-cols-2">
              <section className="min-w-0">
                <SectionHead title="HTTP 层" hint="来自 /metrics 的进程内累计" />
                <HttpOverview
                  http={state.data.http}
                  maxConcurrency={state.data.resilience.concurrency.max_concurrency}
                />
              </section>
              <section className="min-w-0">
                <SectionHead title="审计概览" hint="按动作分类" />
                <AuditOverview audit={state.data.audit} />
              </section>
            </div>

            <section className="min-w-0">
              <UsageBalance balance={state.data.balance} />
            </section>
          </>
        )}
      </div>
    </ConsolePage>
  )
}

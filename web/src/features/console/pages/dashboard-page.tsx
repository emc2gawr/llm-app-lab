/**
 * 仪表盘：进程内累计 + HTTP 层 + 审计概览 + 余额。
 * `/admin/usage` 与 `/metrics` 都是进程内累计，`lab serve` 重启归零；长期历史在日志页。
 */

import { RefreshCwIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { StateError, StateLoading } from "@/components/state"
import { AuditOverview, HttpOverview } from "@/features/console/dashboard-blocks"
import { PageHeader, Panel, StatCard, StatCardRow } from "@/features/console/console-ui"
import { useDashboardData } from "@/features/console/use-dashboard-data"
import { UsageCharts } from "@/features/usage/usage-charts"
import { UsageBalance } from "@/features/usage/usage-tables"
import {
  formatCompact,
  formatInt,
  formatUnixTime,
  formatUsd,
} from "@/lib/format"

export function DashboardPage() {
  const { state, refresh } = useDashboardData()

  const busy = state.phase === "loading"
  const fetchedAt = state.phase === "ready" ? state.fetchedAt : null

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PageHeader
        title="仪表盘"
        actions={
          <>
            {fetchedAt === null ? null : (
              <span className="text-[11px] text-muted-foreground">
                更新于 {formatUnixTime(Math.floor(fetchedAt / 1000))}
              </span>
            )}
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 px-2.5 text-[11px]"
              onClick={refresh}
              disabled={busy}
            >
              <RefreshCwIcon className={busy ? "animate-spin" : undefined} />
              刷新
            </Button>
          </>
        }
      />

      {state.phase === "loading" ? (
        <StateLoading rows={4} />
      ) : state.phase === "error" ? (
        <StateError error={state.error} onRetry={refresh} />
      ) : (
        <>
          <StatCardRow>
            <StatCard
              label="请求数"
              value={formatInt(state.data.usage.requests)}
            />
            <StatCard
              label="Token 总量"
              value={formatCompact(state.data.usage.total_tokens)}
            />
            <StatCard
              label="缓存命中"
              value={formatCompact(state.data.usage.cached_tokens)}
            />
            <StatCard
              label="成本合计"
              value={formatUsd(state.data.usage.cost_usd)}
            />
          </StatCardRow>

          <div className="grid min-w-0 gap-4 lg:grid-cols-3">
            <Panel
              title="调用走势"
              className="lg:col-span-2"
            >
              <UsageCharts usage={state.data.usage} />
            </Panel>
            <div className="flex min-w-0 flex-col gap-4">
              <Panel title="请求统计">
                <HttpOverview
                  http={state.data.http}
                  maxConcurrency={state.data.resilience.concurrency.max_concurrency}
                />
              </Panel>
              <Panel
                title="审计概览"
                actions={
                  <span className="text-[11px] text-muted-foreground">
                    {state.data.audit === null ? "暂不可用" : "最近统计"}
                  </span>
                }
              >
                <AuditOverview audit={state.data.audit} />
              </Panel>
            </div>
          </div>

          {/* 余额块不写标题：`UsageBalance` 自己带一个「余额」小标题，
              两个叠在一起就是屏幕上两个「余额」（P2 账单页踩过一次）。 */}
          <Panel>
            <UsageBalance balance={state.data.balance} />
          </Panel>
        </>
      )}
    </div>
  )
}

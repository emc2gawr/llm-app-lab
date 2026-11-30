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
 *
 * ## 那排药丸装什么
 *
 * 只装 KPI 带与下面各块**都没有**的量：熔断状态、当下在飞请求、超时预算。
 * 把「请求数」再摆一遍不会多出信息，只会让人以为两处数字可能不一致。
 */

import { StateError, StateLoading } from "@/components/state"
import { AuditOverview, HttpOverview } from "@/features/console/dashboard-blocks"
import {
  ConsoleSection,
  ConsoleToolbar,
  StatPill,
  StatPillRow,
} from "@/features/console/console-blocks"
import { ConsolePage } from "@/features/console/console-page"
import { useDashboardData } from "@/features/console/use-dashboard-data"
import { UsageCharts } from "@/features/usage/usage-charts"
import { UsageKpiStrip } from "@/features/usage/usage-kpi-strip"
import { UsageBalance } from "@/features/usage/usage-tables"
import { formatInt } from "@/lib/format"

export function DashboardPage() {
  const { state, refresh } = useDashboardData()
  const busy = state.phase === "loading"
  const fetchedAt = state.phase === "ready" ? state.fetchedAt : null

  return (
    <ConsolePage title="仪表盘" hint="进程内状态 · 重启归零">
      <div className="flex flex-col gap-7">
        <ConsoleToolbar
          description="本进程启动以来的累计调用与运行状态。持久化的用量账单在后续阶段接入，在那之前别把这些数字当账。"
          busy={busy}
          onRefresh={refresh}
          fetchedAt={fetchedAt}
        />

        <UsageKpiStrip state={state} />

        {state.phase === "loading" ? (
          <StateLoading rows={3} />
        ) : state.phase === "error" ? (
          <StateError error={state.error} onRetry={refresh} />
        ) : (
          <>
            <StatPillRow>
              <StatPill
                label="熔断中"
                value={`${formatInt(
                  Object.values(state.data.resilience.circuit_breakers).filter(
                    (breaker) => breaker !== "closed"
                  ).length
                )} / ${formatInt(
                  Object.keys(state.data.resilience.circuit_breakers).length
                )}`}
                tone={
                  Object.values(state.data.resilience.circuit_breakers).some(
                    (breaker) => breaker !== "closed"
                  )
                    ? "danger"
                    : "muted"
                }
              />
              <StatPill
                label="在飞请求"
                value={`${formatInt(
                  state.data.resilience.concurrency.in_flight
                )} / ${formatInt(
                  state.data.resilience.concurrency.max_concurrency
                )}`}
              />
              <StatPill
                label="超时"
                value={`${formatInt(
                  state.data.resilience.timeouts.connect_s
                )}s / ${formatInt(state.data.resilience.timeouts.read_s)}s`}
              />
              <StatPill
                label="模型"
                value={formatInt(Object.keys(state.data.usage.by_model).length)}
              />
            </StatPillRow>

            <ConsoleSection title="调用走势" hint="最近 200 次调用">
              <UsageCharts usage={state.data.usage} />
            </ConsoleSection>

            <div className="grid min-w-0 gap-7 lg:grid-cols-2">
              <ConsoleSection title="HTTP 层" hint="来自 /metrics 的进程内累计">
                <HttpOverview
                  http={state.data.http}
                  maxConcurrency={
                    state.data.resilience.concurrency.max_concurrency
                  }
                />
              </ConsoleSection>
              <ConsoleSection title="审计概览" hint="按动作分类">
                <AuditOverview audit={state.data.audit} />
              </ConsoleSection>
            </div>

            <ConsoleSection title="余额" hint="各渠道账单接口的最新样本">
              <UsageBalance balance={state.data.balance} />
            </ConsoleSection>
          </>
        )}
      </div>
    </ConsolePage>
  )
}

/** 两张走势图：累积成本与单次延迟。自绘 SVG，无 y 轴刻度，绝对值在标题右侧。 */

import type { ReactNode } from "react"

import { StateEmpty } from "@/components/state"
import {
  AnalyticsLineChart,
  type AnalyticsDataPoint,
} from "@/components/ui/analytics-chart"
import type { RecentUsage, UsageSnapshot } from "@/lib/api"
import { formatInt, formatMs, formatUsd } from "@/lib/format"

const CHART_HEIGHT = 200

/** 逐条累加 `recent` 的 `cost_usd`；后端没有时间序列聚合端点。 */
function toCostPoints(recent: RecentUsage[]): AnalyticsDataPoint[] {
  let running = 0
  return recent.map((row, index) => {
    running += row.cost_usd
    return {
      date: String(index + 1),
      label: `第 ${index + 1} 次`,
      value: running,
    }
  })
}

function toLatencyPoints(recent: RecentUsage[]): AnalyticsDataPoint[] {
  return recent.map((row, index) => ({
    date: String(index + 1),
    label: `第 ${index + 1} 次`,
    value: row.latency_ms,
  }))
}

/** x 轴是「第几次请求」而非时间（没有时间序列端点）。 */
function formatRequestDate(raw: string): string {
  return `第 ${raw} 次请求`
}

function ChartFrame({
  title,
  meta,
  children,
}: {
  title: string
  meta: string
  children: ReactNode
}) {
  return (
    <div className="min-w-0">
      <div className="flex items-baseline justify-between gap-3">
        <h3 className="text-[13.5px] font-medium tracking-tight">{title}</h3>
        <p className="shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground">
          {meta}
        </p>
      </div>
      {children}
    </div>
  )
}

export function UsageCharts({ usage }: { usage: UsageSnapshot }) {
  const recent = usage.recent

  if (recent.length === 0) {
    return (
      <StateEmpty
        title="还没有调用记录"
      />
    )
  }

  // 一个点连不成线，读数在 KPI 带与两张表里都有，故不渲染两张图。
  if (recent.length < 2) {
    return (
      <StateEmpty
        title="调用还不够画走势"
      />
    )
  }

  const latencies = recent.map((row) => row.latency_ms)
  const average =
    latencies.reduce((sum, value) => sum + value, 0) / latencies.length
  const peak = latencies.reduce((max, value) => Math.max(max, value), 0)

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <ChartFrame
        title="累积成本"
        meta={`${formatUsd(usage.cost_usd)} · 最近 ${formatInt(recent.length)} 次`}
      >
        <AnalyticsLineChart
          data={toCostPoints(recent)}
          height={CHART_HEIGHT}
/** 空数组 = 不要常驻 tooltip；不传时上游默认钉住最新点。 */
          pinnedIndices={[]}
          formatValue={formatUsd}
          formatDate={formatRequestDate}
        />
      </ChartFrame>
      <ChartFrame
        title="单次延迟"
        meta={`平均 ${formatMs(average)} · 峰值 ${formatMs(peak)}`}
      >
        <AnalyticsLineChart
          data={toLatencyPoints(recent)}
          height={CHART_HEIGHT}
          pinnedIndices={[]}
          formatValue={formatMs}
          formatDate={formatRequestDate}
        />
      </ChartFrame>
    </div>
  )
}

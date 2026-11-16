/**
 * 「使用量与账单」的两张走势图。
 *
 * ## 为什么是自绘 SVG，不是图表库
 *
 * 这里原来用 recharts。它是主 chunk 里最贵的一块：911 kB 的包体有 370 kB
 * 来自它（40%），而全站只需要两条单序列折线。换成
 * `web/src/components/ui/analytics-chart.tsx`（自绘 SVG）后主 chunk 降到
 * 547 kB，recharts 整个依赖删掉。
 *
 * 代价是没有 y 轴刻度。补法不是把刻度手画回来，而是把绝对值放到标题右侧
 * （`chart-meta`），悬停时 tooltip 给全精度 —— 读者要的是"现在多少、怎么变
 * 的"，不是"这条线在 0.0173 处的截距"。
 *
 * 只要单序列折线就够：成本是累积量、延迟是逐次量，拆成多序列反而要读图例。
 */

import type { ReactNode } from "react"

import { StateEmpty } from "@/components/state"
import {
  AnalyticsLineChart,
  type AnalyticsDataPoint,
} from "@/components/ui/analytics-chart"
import type { RecentUsage, UsageSnapshot } from "@/lib/api"
import { formatInt, formatMs, formatUsd } from "@/lib/format"

/**
 * 两张图上下排，各 200px。
 *
 * 设置弹窗内容区只有约 40rem 宽，并排两张图每张不到 19rem，x 轴标签会挤成
 * 一坨；上下排总高约 480px，正好一屏能同时看到成本与延迟的拐点是同一处。
 */
const CHART_HEIGHT = 200

/**
 * 累积成本：把 `recent` 逐条加总。
 *
 * 后端只给单次 `cost_usd`，没有时间序列聚合端点；200 条明细逐条累加就是
 * 这条曲线，也是"钱是怎么花出去的"最直白的读法。
 */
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

/** 单次延迟：一次调用一个点，尖峰就是那一次慢请求。 */
function toLatencyPoints(recent: RecentUsage[]): AnalyticsDataPoint[] {
  return recent.map((row, index) => ({
    date: String(index + 1),
    label: `第 ${index + 1} 次`,
    value: row.latency_ms,
  }))
}

/** x 轴刻度文案：横轴是"第几次请求"，不是时间（没有时间序列端点）。 */
function formatRequestDate(raw: string): string {
  return `第 ${raw} 次请求`
}

/** 标题 + 右侧绝对值 + 图。 */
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

  // 没有调用就没什么可画的。一张空坐标系看起来像"出错了"，不如直接说清楚。
  if (recent.length === 0) {
    return (
      <StateEmpty
        title="还没有调用记录"
        description="随便发一次对话或检索就会出现在这里。"
      />
    )
  }

  // 一个点连不成线：`AnalyticsLineChart` 会把它画在正中间，看起来像"图挂了"。
  // 读数在 KPI 带与两张表里都有，这里少两张图不损失信息。
  if (recent.length < 2) {
    return (
      <StateEmpty
        title="调用还不够画走势"
        description="再有几次调用，这里就会出现累积成本与单次延迟的曲线。"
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
          /**
           * 空数组 = 不要常驻 tooltip。不传时上游默认钉住 `[2, len-1]`，
           * 于是最新那个点的卡片会永久浮在图上，盖住曲线本身。
           */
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

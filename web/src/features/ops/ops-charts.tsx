/**
 * 运行状态页的两张图：成本累积曲线、延迟分布。
 *
 * 为什么这两张值得占地方：`recent[]` 里 20 行数字，看表格只能读到"某一次很慢"，
 * 看不出"是不是越来越慢"；累积成本曲线能直接回答"这一轮实验烧了多少钱"。
 *
 * ## 为什么不用 recharts
 *
 * 这两张图原来用 recharts（`ui/chart.tsx` + LineChart/BarChart）。recharts 在
 * 主 chunk 里占约 370 kB —— 整个 bundle 911 kB 的 40%，只为了两张合计不到
 * 200 行配置的图。换成 `ui/analytics-chart.tsx`（拷自 cult-ui，MIT）后主 chunk
 * 降到 547 kB，recharts 依赖整个删掉。
 *
 * ## 换掉之后失去了 y 轴刻度，怎么补
 *
 * recharts 版有两条坐标轴（`axisUsd` / `axisMs` 两个 tickFormatter）。新图没有轴，
 * 所以补两处，合起来覆盖原来轴承担的信息：
 *
 *   1. 图上方一行固定文字给出绝对值 —— 累计总额 / 平均值与峰值。
 *      曲线回答趋势，这一行回答"现在是多少"，原来由 y 轴读出来。
 *   2. 悬停显示 tooltip，数值用 `formatUsd` / `formatMs` 的完整精度。
 *      这比 y 轴刻度更准：原来的 `axisUsd` 为了塞进轴宽做过位数截断
 *      （那段注释记着"九个字符塞不进轴宽，recharts 会把首字符裁掉"），
 *      tooltip 没有这个约束。
 *
 * 没有做「常驻 tooltip」（图组件支持 `pinnedIndices`）：双列布局下每张图只有
 * 约 300px 宽，一张 tooltip 卡片会盖掉右侧三分之一，比省下的那点信息更亏。
 */

import {
  AnalyticsLineChart,
  type AnalyticsDataPoint,
} from "@/components/ui/analytics-chart"
import { formatInt, formatMs, formatUsd } from "@/lib/format"
import type { RecentUsage } from "@/lib/api"

/**
 * `recent[]`（时间正序）→ 图组件的行。
 *
 * `date` 放序号：图组件把它当 tooltip 标题的原料，下面 `formatPointDate`
 * 再变成「第 N 次请求」。`label` 是 tooltip 里数值前面那个标签，就是序列名。
 */
function toPoints(
  recent: RecentUsage[],
  series: string,
  value: (row: RecentUsage, runningCost: number) => number,
): AnalyticsDataPoint[] {
  let runningCost = 0
  return recent.map((row, index) => {
    runningCost += row.cost_usd
    return { date: String(index + 1), label: series, value: value(row, runningCost) }
  })
}

/** 序号 → 「第 N 次请求」。上游格式化日期，我们没有真实时间戳。 */
function formatPointDate(raw: string): string {
  return `第 ${raw} 次请求`
}

/** 图上方那行标题 + 绝对值。两张图共用同一套排版，避免两处各写一遍。 */
function ChartHeader({ title, value }: { title: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-2">
      <div className="text-muted-foreground text-xs">{title}</div>
      <div className="text-xs tabular-nums">{value}</div>
    </div>
  )
}

export function CostChart({ recent }: { recent: RecentUsage[] }) {
  if (recent.length === 0) {
    return null
  }
  const points = toPoints(recent, "累积成本", (_row, runningCost) => runningCost)
  const total = points[points.length - 1].value

  return (
    <div className="flex min-w-0 flex-col gap-1">
      <ChartHeader
        title={`累积成本（最近 ${formatInt(recent.length)} 次）`}
        value={formatUsd(total)}
      />
      <AnalyticsLineChart
        data={points}
        formatDate={formatPointDate}
        formatValue={formatUsd}
        height={200}
        pinnedIndices={[]}
      />
    </div>
  )
}

export function LatencyChart({ recent }: { recent: RecentUsage[] }) {
  if (recent.length === 0) {
    return null
  }
  const points = toPoints(recent, "延迟", (row) => row.latency_ms)
  const latencies = recent.map((row) => row.latency_ms)
  const peak = Math.max(...latencies)
  const average = latencies.reduce((sum, value) => sum + value, 0) / latencies.length

  return (
    <div className="flex min-w-0 flex-col gap-1">
      <ChartHeader
        title={`单次延迟（最近 ${formatInt(recent.length)} 次）`}
        value={`平均 ${formatMs(average)} · 峰值 ${formatMs(peak)}`}
      />
      <AnalyticsLineChart
        data={points}
        formatDate={formatPointDate}
        formatValue={formatMs}
        height={200}
        pinnedIndices={[]}
      />
    </div>
  )
}

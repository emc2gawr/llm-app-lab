/**
 * 运行状态页的两张图：成本累积曲线、延迟分布。
 *
 * 为什么这两张值得占地方：`recent[]` 里 20 行数字，看表格只能读到"某一次很慢"，
 * 看不出"是不是越来越慢"；累积成本曲线能直接回答"这一轮实验烧了多少钱"。
 *
 * 数据只有最近 20 条，所以两张图都标"最近 20 次请求"，
 * 避免读者把它当成全量统计。
 */

import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  XAxis,
  YAxis,
} from "recharts"

import {
  ChartContainer,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart"
import { formatInt, formatMs, formatUsd } from "@/lib/format"
import type { RecentUsage } from "@/lib/api"

const costConfig = {
  cost: { label: "累积成本", color: "var(--chart-1)" },
} satisfies ChartConfig

const latencyConfig = {
  latency: { label: "延迟", color: "var(--chart-2)" },
} satisfies ChartConfig

/** 把 `recent[]`（时间正序）加工成图表用的行：序号 + 累积成本 + 单次延迟。 */
function toChartRows(recent: RecentUsage[]) {
  let running = 0
  return recent.map((row, index) => {
    running += row.cost_usd
    return {
      index: index + 1,
      label: `#${index + 1}`,
      cost: running,
      latency: row.latency_ms,
      requestId: row.request_id,
    }
  })
}

/**
 * 延迟轴的刻度格式化。
 *
 * 不能直接用 `formatMs`：它会在 1000ms 处换成秒，于是同一根轴上出现
 * 「1.35 s」在「900 ms」下面 —— 数字在变大、单位在变小，肉眼读出来是反的。
 * 坐标轴必须单位统一，所以这里固定用毫秒。
 */
function axisMs(value: number): string {
  return `${formatInt(value)} ms`
}

/**
 * 成本轴的刻度格式化。
 *
 * 同样不能用 `formatUsd`：它对小额度会开到 8 位小数（$0.00003500），
 * 九个字符塞不进轴宽，recharts 会把首字符裁掉，刻度看起来像 `i0.000105`。
 * 这里按量级固定位数，且保证同一根轴上位数一致（要么都是整数，要么都是 6 位）。
 */
function axisUsd(value: number): string {
  if (value === 0) {
    return "$0"
  }
  const magnitude = Math.abs(value)
  if (magnitude >= 1) {
    return `$${value.toFixed(2)}`
  }
  if (magnitude >= 0.01) {
    return `$${value.toFixed(3)}`
  }
  return `$${value.toFixed(6)}`
}

export function CostChart({ recent }: { recent: RecentUsage[] }) {
  const rows = toChartRows(recent)

  return (
    <div className="flex min-w-0 flex-col gap-1">
      <div className="text-muted-foreground text-xs">累积成本（最近 20 次）</div>
      <ChartContainer config={costConfig} className="aspect-[5/2] w-full">
        <LineChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid vertical={false} />
          <XAxis
            dataKey="label"
            tickLine={false}
            axisLine={false}
            tickMargin={6}
            minTickGap={16}
          />
          <YAxis
            tickLine={false}
            axisLine={false}
            width={72}
            tickFormatter={axisUsd}
          />
          <ChartTooltip
            content={
              <ChartTooltipContent
                indicator="line"
                formatter={(value) => formatUsd(Number(value))}
              />
            }
          />
          <Line
            dataKey="cost"
            type="monotone"
            stroke="var(--color-cost)"
            strokeWidth={2}
            dot={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ChartContainer>
    </div>
  )
}

export function LatencyChart({ recent }: { recent: RecentUsage[] }) {
  const rows = toChartRows(recent)

  return (
    <div className="flex min-w-0 flex-col gap-1">
      <div className="text-muted-foreground text-xs">单次延迟（最近 20 次）</div>
      <ChartContainer config={latencyConfig} className="aspect-[5/2] w-full">
        <BarChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid vertical={false} />
          <XAxis
            dataKey="label"
            tickLine={false}
            axisLine={false}
            tickMargin={6}
            minTickGap={16}
          />
          <YAxis
            tickLine={false}
            axisLine={false}
            width={78}
            tickFormatter={axisMs}
          />
          <ChartTooltip
            content={
              <ChartTooltipContent
                indicator="line"
                formatter={(value) => formatMs(Number(value))}
              />
            }
          />
          <Bar
            dataKey="latency"
            fill="var(--color-latency)"
            radius={2}
            isAnimationActive={false}
          />
        </BarChart>
      </ChartContainer>
    </div>
  )
}

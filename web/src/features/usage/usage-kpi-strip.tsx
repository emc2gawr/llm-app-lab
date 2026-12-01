/** 「使用量与账单」的 KPI 带：三列网格，六项是同一份账本的切面。 */

import {
  formatInt,
  formatMs,
  formatPct,
} from "@/lib/format"
import { Skeleton } from "@/components/ui/skeleton"
import { cn } from "cn"

import { costText, type UsageState } from "@/features/usage/use-usage-data"

function KpiCell({
  label,
  value,
  note,
  danger,
  loading,
}: {
  label: string
  value: string
  note?: string
  danger?: boolean
  loading?: boolean
}) {
  return (
    <div className="min-w-0">
      {loading ? (
        <>
          <Skeleton className="h-2.5 w-12" />
          <Skeleton className="mt-2 h-5 w-20" />
        </>
      ) : (
        <>
          <p className="text-[11px] leading-none text-muted-foreground">
            {label}
          </p>
          <span
            className={cn(
              "mt-1.5 block truncate text-[22px] font-medium leading-none tabular-nums tracking-tight",
              danger && "text-red-600 dark:text-red-400"
            )}
            title={value}
          >
            {value}
          </span>
          {/* 固定行高：六格说明有长有短，缺一行会让下面的内容跟着错位。 */}
          {note ? (
            <p
              className="mt-1 h-3 truncate text-[11px] leading-none text-muted-foreground/60"
              title={note}
            >
              {note}
            </p>
          ) : (
            <span className="mt-1 block h-3" aria-hidden />
          )}
        </>
      )}
    </div>
  )
}

/** KPI 带：三态同形，error 显示 `—`，不留上一轮的旧值。 */
export function UsageKpiStrip({ state }: { state: UsageState }) {
  const loading = state.phase === "loading"
  const ready = state.phase === "ready" ? state.data : null

  const usage = ready?.usage ?? null
  const hasData = ready !== null
  const breakers = Object.values(ready?.resilience.circuit_breakers ?? {})
  const openBreakers = breakers.filter((value) => value === "open").length

  const latencies = (usage?.recent ?? []).map((row) => row.latency_ms)
  const averageLatency =
    latencies.length > 0
      ? latencies.reduce((sum, value) => sum + value, 0) / latencies.length
      : null

  const promptTokens = usage?.prompt_tokens ?? 0
  const cachedTokens = usage?.cached_tokens ?? 0
  const cacheRate =
    cachedTokens > 0 && promptTokens > 0 ? cachedTokens / promptTokens : null

  return (
    <div className="grid grid-cols-2 gap-x-8 gap-y-5 sm:grid-cols-3">
      <KpiCell
        label="请求数"
        loading={loading}
        value={usage ? formatInt(usage.requests) : "—"}
      />
      <KpiCell
        label="累计成本"
        loading={loading}
        value={
          usage ? costText(usage.cost_usd, usage.total_tokens) : "—"
        }
      />
      <KpiCell
        label="Token 总量"
        loading={loading}
        value={usage ? formatInt(usage.total_tokens) : "—"}
      />
      <KpiCell
        label="缓存命中"
        loading={loading}
        value={cacheRate === null ? "—" : formatPct(cacheRate)}
      />
      <KpiCell
        label="平均延迟"
        loading={loading}
        value={averageLatency === null ? "—" : formatMs(averageLatency)}
      />
      <KpiCell
        label="故障渠道"
        loading={loading}
        value={
          hasData
            ? `${formatInt(openBreakers)} / ${formatInt(breakers.length)}`
            : "—"
        }
        danger={openBreakers > 0}
      />
    </div>
  )
}

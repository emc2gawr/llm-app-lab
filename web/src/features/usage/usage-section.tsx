/**
 * 设置弹窗里的「使用量与账单」分区。
 *
 * 只作为 `settings-dialog.tsx` 的一个 tab 存在，不导出页面级组件（这个分区
 * 没有独立路由，也不该有）。
 *
 * ## 信息架构
 *
 * 一道纵轴，从粗到细：KPI 带（六个数）→ 两张走势图（怎么变的）→ 两张表
 * （具体是谁）→ 折叠的「运行健康」（后端自己的状态，默认不看）。
 *
 * ## 这里的数字是内存账本，不是账单
 *
 * 后端 `/admin/usage` 的 docstring 明写「内存账本，进程重启归零；生产要接
 * Postgres/Prometheus」。所以页头那句「本进程启动以来的累计。重启归零」是
 * 必要信息，不是客套 —— 少了它，读的人会把这页当成持久化用量账单。
 */

import { useState } from "react"
import { ChevronRightIcon, RefreshCwIcon } from "lucide-react"

import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import { SettingsPageHeader } from "@/features/settings/settings-chrome"
import type { ResilienceSnapshot } from "@/lib/api"
import { formatInt, formatUnixTime } from "@/lib/format"
import { useAppState } from "@/lib/app-state"
import { cn } from "cn"

import { collapsePanel } from "@/components/assistant-ui/elements/surfaces"
import { UsageCharts } from "@/features/usage/usage-charts"
import { UsageKpiStrip } from "@/features/usage/usage-kpi-strip"
import { UsageBalance, UsageTables } from "@/features/usage/usage-tables"
import { useUsageData } from "@/features/usage/use-usage-data"

/**
 * 熔断器状态的色点。
 *
 * 颜色只标状态、不标层级（`DESIGN.md` 规则 5）：绿=正常放行，蓝=半开试探，
 * 红=断开。只在本文件用，所以留在这里不导出。
 */
const BREAKER_DOTS: Record<string, string> = {
  closed: "bg-emerald-500",
  half_open: "bg-blue-500 dark:bg-blue-400",
  open: "bg-red-500",
}

function breakerDot(state: string): string {
  return BREAKER_DOTS[state] ?? "bg-foreground/30"
}

/**
 * 折叠的「运行健康」。
 *
 * 从原来独立的运行状态页降级过来的：并发 / 排队 / 超时原本是那一页的主体，
 * 但对设置面板的读者来说属于"出问题时才看"的信息，所以默认收起。
 *
 * **没有**搬 `/metrics` 的 Prometheus 原文 —— 那段给运维抓取用，端点保留，
 * 但对用户没有可得出的结论。
 */
function HealthBlock({ resilience }: { resilience: ResilienceSnapshot }) {
  const [open, setOpen] = useState(false)
  const breakers = Object.entries(resilience.circuit_breakers)
  const { concurrency, timeouts } = resilience

  const facts = [
    {
      label: "并发",
      value: `${formatInt(concurrency.in_flight)} / ${formatInt(concurrency.max_concurrency)}`,
    },
    { label: "排队超时", value: `${concurrency.queue_timeout_s} s` },
    { label: "连接", value: `${timeouts.connect_s} s` },
    { label: "读取", value: `${timeouts.read_s} s` },
  ]

  return (
    <Collapsible open={open} onOpenChange={setOpen} className="group/health min-w-0">
      <CollapsibleTrigger className="flex w-full items-center gap-2 py-1 text-left">
        <ChevronRightIcon
          className="size-3.5 shrink-0 text-muted-foreground transition-transform duration-200 group-data-[state=open]/health:rotate-90 motion-reduce:transition-none"
          aria-hidden="true"
        />
        <span className="text-[13.5px] font-medium tracking-tight">运行健康</span>
        <span className="text-xs text-muted-foreground">
          并发 / 超时 / 熔断
        </span>
      </CollapsibleTrigger>
      <CollapsibleContent className={collapsePanel}>
        <div className="flex min-w-0 flex-col gap-4 pt-3">
          <div className="grid grid-cols-2 gap-x-6 gap-y-3 sm:grid-cols-4">
            {facts.map((fact) => (
              <div key={fact.label} className="min-w-0">
                <p className="text-[11px] leading-none text-muted-foreground">
                  {fact.label}
                </p>
                <p className="mt-1.5 block truncate text-[13px] tabular-nums">
                  {fact.value}
                </p>
              </div>
            ))}
          </div>

          {breakers.length > 0 ? (
            <div className="min-w-0">
              <p className="text-[11px] leading-none text-muted-foreground">
                熔断器
              </p>
              <ul className="mt-2 flex flex-col gap-1.5">
                {breakers.map(([name, breakerState]) => (
                  <li
                    key={name}
                    className="flex min-w-0 items-center gap-2 text-[13px]"
                  >
                    <span
                      className={cn(
                        "size-1.5 shrink-0 rounded-full",
                        breakerDot(breakerState)
                      )}
                      aria-hidden="true"
                    />
                    <span className="min-w-0 truncate font-mono text-[11px]">
                      {name}
                    </span>
                    <span className="shrink-0 font-mono text-[11px] text-muted-foreground">
                      {breakerState}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ) : (
            <p className="text-xs text-muted-foreground">
              后端没有注册熔断器。
            </p>
          )}
        </div>
      </CollapsibleContent>
    </Collapsible>
  )
}

export function UsageSection() {
  const { state, refresh } = useUsageData()
  const { openSettings } = useAppState()

  const fetchedAt = state.phase === "ready" ? state.fetchedAt : null
  const busy = state.phase === "loading"

  return (
    <div className="flex min-w-0 flex-col gap-6">
      <div className="flex items-start justify-between gap-3">
        <SettingsPageHeader title="使用量与账单" />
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
        <StateLoading rows={4} />
      ) : state.phase === "error" ? (
        <StateError
          error={state.error}
          onRetry={refresh}
          onOpenToken={() => openSettings("token")}
        />
      ) : (
        <>
          <UsageCharts usage={state.data.usage} />
          <UsageTables usage={state.data.usage} />
          <UsageBalance balance={state.data.balance} />
          <HealthBlock resilience={state.data.resilience} />
        </>
      )}
    </div>
  )
}

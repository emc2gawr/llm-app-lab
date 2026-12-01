/** 仪表盘下半部两块：HTTP 层读数与审计概览；不画卡片、不加边框（页面外壳已是那张纸）。 */

import { ChevronRightIcon } from "lucide-react"

import { navigate } from "@/console/router"
import type { AuditStats } from "@/lib/api"
import { formatInt, formatMs, formatPct } from "@/lib/format"
import type { HttpMetrics } from "@/lib/prometheus"
import { cn } from "cn"

/** 一格：微标签 + 数字 + 一行可选注解。与设置里 KPI 带的格子同构。 */
function Cell({
  label,
  value,
  note,
  danger,
}: {
  label: string
  value: string
  note?: string
  danger?: boolean
}) {
  return (
    <div className="min-w-0">
      <p className="text-[11px] leading-none text-muted-foreground">{label}</p>
      <p
        className={cn(
          "mt-1.5 block truncate text-[15px] font-medium tabular-nums",
          // 颜色只标状态：5xx 真的出现了才红，正常态用默认前景色。
          danger && "text-red-600 dark:text-red-400"
        )}
      >
        {value}
      </p>
      {note === undefined ? null : (
        <p className="mt-1 truncate text-[11px] text-muted-foreground">{note}</p>
      )}
    </div>
  )
}

/**
 * `/metrics` 四项读数：进程启动以来的累计平均（瞬时 QPS / P95 看 Prometheus）。
 * 排成 2×2：半屏宽下四格并排会把注解截成省略号。
 */
export function HttpOverview({
  http,
  maxConcurrency,
}: {
  http: HttpMetrics | null
  maxConcurrency?: number
}) {
  if (http === null) {
    return <p className="text-xs text-muted-foreground">拉不到 /metrics。</p>
  }

  const errorRate =
    http.requests > 0
      ? (http.clientErrors + http.serverErrors) / http.requests
      : null

  return (
    <div className="grid grid-cols-2 gap-x-6 gap-y-4">
      <Cell label="请求数" value={formatInt(http.requests)} />
      <Cell
        label="错误率"
        value={formatPct(errorRate, 2)}
        danger={http.serverErrors > 0}
      />
      <Cell
        label="平均耗时"
        value={formatMs(http.avgDurationMs)}
      />
      <Cell
        label="当前并发"
        value={
          maxConcurrency === undefined
            ? formatInt(http.inFlight)
            : `${formatInt(http.inFlight)} / ${formatInt(maxConcurrency)}`
        }
      />
    </div>
  )
}

/** 审计动作中文名；键必须与 `src/lab/audit.py` 的 `ACTIONS` 对应，缺了显示原始值。 */
const ACTION_LABELS: Record<string, string> = {
  "tool.call": "工具调用",
  "approval.request": "审批请求",
  "approval.decide": "审批决定",
  "config.change": "配置变更",
  "document.change": "知识库变更",
  "sandbox.run": "沙箱执行",
}

/** 最多画几条动作。 */
const TOP_ACTIONS = 5

/** 审计概览：总数 + 前几类动作；条形是固定宽度轨道 + 按比例填充。 */
export function AuditOverview({ audit }: { audit: AuditStats | null }) {
  if (audit === null) {
    return <p className="text-xs text-muted-foreground">拉不到审计统计。</p>
  }

  const total = Object.values(audit.counts).reduce(
    (sum, count) => sum + count,
    0
  )
  const rows = Object.entries(audit.counts)
    .sort((left, right) => right[1] - left[1])
    .slice(0, TOP_ACTIONS)
  const peak = rows.length > 0 ? rows[0][1] : 0

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <div className="flex items-baseline justify-between gap-3">
        <p className="text-[15px] font-medium tabular-nums">
          {formatInt(total)}
          <span className="ml-1.5 text-[11px] font-normal text-muted-foreground">
            条记录
          </span>
        </p>
        <button
          type="button"
          onClick={() => navigate("audit")}
          className="flex shrink-0 items-center gap-0.5 text-[11px] text-muted-foreground transition-colors duration-200 hover:text-foreground"
        >
          查看全部
          <ChevronRightIcon className="size-3" aria-hidden="true" />
        </button>
      </div>

      {rows.length === 0 ? (
        <p className="text-xs leading-relaxed text-muted-foreground">
          还没有审计记录。工具调用、配置变更这类动作发生后才会出现。
        </p>
      ) : (
        <ul className="flex min-w-0 flex-col gap-2.5">
          {rows.map(([action, count]) => (
            <li key={action} className="flex min-w-0 items-center gap-3">
              <span className="w-20 shrink-0 truncate text-[13px]">
                {ACTION_LABELS[action] ?? action}
              </span>
              <span
                className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-foreground/[0.06]"
                aria-hidden="true"
              >
                <span
                  className="block h-full rounded-full bg-foreground/45"
                  style={{
                    width: `${peak > 0 ? Math.max(4, (count / peak) * 100) : 0}%`,
                  }}
                />
              </span>
              <span className="w-10 shrink-0 text-right text-[11px] tabular-nums text-muted-foreground">
                {formatInt(count)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

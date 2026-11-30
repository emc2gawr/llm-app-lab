/**
 * 仪表盘下半部的两个小结块：HTTP 层读数与审计概览。
 *
 * 拆出这个文件是为了让 `dashboard-page.tsx` 只负责「排布与状态」，
 * 这两块只负责「把一份数据画成几行字」。
 *
 * 样式上都刻意**不画卡片、不加边框**（`DESIGN.md` 规则 2：一屏只有一档表面）：
 * 页面外壳已经是 `ConsolePage` 的那张纸，里面再用分隔线切一次就变成三档。
 * 表头靠字号和灰阶分层，不靠描边。
 */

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
 * `/metrics` 的四项读数。
 *
 * 这里算的是进程启动以来的累计平均 —— 瞬时 QPS 与 P95 要看 Prometheus 的
 * `rate(...)` / `histogram_quantile(...)`，仪表盘不假装自己有窗口数据
 * （页面标题与页面说明都写了「重启归零」）。
 *
 * 排成 2×2 而不是一行四格：这一块只占半屏宽，四格并排时每格约 90px，
 * 「含健康检查等全部路径」这种注解会被截成省略号 —— 截断的注解等于没写。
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
        note={`4xx ${formatInt(http.clientErrors)} · 5xx ${formatInt(http.serverErrors)}`}
        danger={http.serverErrors > 0}
      />
      <Cell
        label="平均耗时"
        value={formatMs(http.avgDurationMs)}
        note="含健康检查等全部路径"
      />
      <Cell
        label="当前并发"
        value={
          maxConcurrency === undefined
            ? formatInt(http.inFlight)
            : `${formatInt(http.inFlight)} / ${formatInt(maxConcurrency)}`
        }
        note={maxConcurrency === undefined ? undefined : "含本次刷新的请求"}
      />
    </div>
  )
}

/**
 * 审计动作的中文名。
 *
 * 键必须与 `src/lab/audit.py` 的 `ACTIONS` 一一对应；后端加了新动作而这里没加，
 * 界面就显示原始值（`document.change` 这种），不会渲染成空白。
 */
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

/**
 * 审计概览：总数 + 前几类动作的相对大小。
 *
 * 条形是**固定宽度的轨道 + 按比例的填充**，不是整行拉满的下划线：
 * 拉满的细线在视觉上更像「画到一半的分隔线」，读者会去找被截断的原因。
 */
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

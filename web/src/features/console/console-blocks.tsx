/**
 * 控制台共用小构件：页面工具条、小节、读数药丸、筛选条外框。
 */

import type { ReactNode } from "react"
import { RefreshCwIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { formatUnixTime } from "@/lib/format"
import { cn } from "@/lib/utils"

/** 页面顶部工具条：左边一句话说明这页，右边「刷新 + 更新时间」；`actions` 排在刷新左边。 */
export function ConsoleToolbar({
  description,
  busy,
  onRefresh,
  fetchedAt,
  actions,
}: {
  description: ReactNode
  busy: boolean
  onRefresh: () => void
  /** 毫秒时间戳；`null` 表示还没成功拉过数据。 */
  fetchedAt: number | null
  /** 页面级动作（主按钮），排在「刷新」左边。 */
  actions?: ReactNode
}) {
  return (
    <div className="flex items-start justify-between gap-4">
      <p className="min-w-0 text-xs leading-relaxed text-muted-foreground">
        {description}
      </p>
      <div className="flex shrink-0 items-center gap-2">
        {actions}
        <div className="flex flex-col items-end gap-1">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={onRefresh}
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
    </div>
  )
}

/** 一个小节：块头（标题 + 可选说明 / 右侧动作）+ 正文；`divided` 用 `border-t` 分隔。 */
export function ConsoleSection({
  title,
  hint,
  actions,
  divided = true,
  className,
  children,
}: {
  title: string
  hint?: ReactNode
  /** 右侧动作（链接、按钮）。给了它就不再显示 `hint`，两者都在会挤。 */
  actions?: ReactNode
  divided?: boolean
  className?: string
  children: ReactNode
}) {
  return (
    <section
      className={cn("min-w-0", divided && "border-t border-border/60 pt-6", className)}
    >
      <div className="mb-3 flex items-baseline justify-between gap-3">
        <h2 className="text-[13.5px] font-medium tracking-tight">{title}</h2>
        {actions ?? (
          hint === undefined ? null : (
            <p className="text-[11px] text-muted-foreground">{hint}</p>
          )
        )}
      </div>
      {children}
    </section>
  )
}

/** 读数药丸：标签 + 等宽数字；`tone="danger"` 只给真出事的读数，正常的 0 不染色。 */
export function StatPill({
  label,
  value,
  tone = "muted",
}: {
  label: string
  value: ReactNode
  tone?: "muted" | "danger"
}) {
  return (
    <span className="inline-flex h-7 items-center gap-2 rounded-md bg-foreground/[0.05] px-2.5 text-[11px] leading-none">
      <span
        className={cn(
          "h-3 w-px rounded-full",
          tone === "danger" ? "bg-red-500/70" : "bg-foreground/25"
        )}
        aria-hidden="true"
      />
      <span className="text-muted-foreground">{label}</span>
      <span
        className={cn(
          "font-mono font-medium tabular-nums",
          tone === "danger" ? "text-red-600 dark:text-red-400" : "text-foreground/85"
        )}
      >
        {value}
      </span>
    </span>
  )
}

/** 一排药丸。窄屏自动折行，不横向滚动。 */
export function StatPillRow({
  className,
  children,
}: {
  className?: string
  children: ReactNode
}) {
  return (
    <div className={cn("flex flex-wrap items-center gap-2", className)}>
      {children}
    </div>
  )
}

/** 筛选条外框：控制簇统一的浅底一格。 */
export function Toolbar({
  className,
  children,
}: {
  className?: string
  children: ReactNode
}) {
  return (
    <div
      className={cn(
        "flex flex-wrap items-center gap-2 rounded-lg bg-foreground/[0.03] p-2.5",
        className
      )}
    >
      {children}
    </div>
  )
}

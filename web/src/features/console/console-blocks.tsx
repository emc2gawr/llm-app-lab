/**
 * 控制台共用的小构件：页面工具条、小节、读数药丸、筛选条外框。
 *
 * ## 版式借自哪里
 *
 * 结构照 new-api 抄（`E:\learn\_ref\new-api`，AGPL，只看不拷）：
 *
 * - `features/dashboard/components/ui/panel-wrapper.tsx` —— 块头是
 *   「标题 / 描述 / 右侧动作」三段一行的结构，正文铺在下面；
 * - `features/usage-logs/components/common-logs-stats.tsx` 的 `StatBadge` ——
 *   一排「标签 + 等宽数字」的小药丸，放在工具条上与筛选结果同一视线；
 * - `features/usage-logs/components/logs-filter-toolbar.tsx` —— 筛选条是
 *   「控制簇一格浅底 + 左侧统计 / 右侧动作」的排布，不是散落的表单控件。
 *
 * ## 为什么没有照抄它的外框
 *
 * new-api 的每个面板都是 `rounded-2xl border bg-card shadow-xs` 的独立卡片，
 * 而我们这边 `DESIGN.md` 规则 1 是**一屏只有一层纸**（页面外壳已经是那张纸），
 * 纸里再套带边框的圆角块就变成双层容器 —— 那正是 `DESIGN.md` 开头几行
 * 列出的第一个问题。
 *
 * 折中：借它的**内容结构**（块头三段、药丸读数、控制簇排布），
 * 不借**容器外框**（改用 `border-t` 分隔 + 浅底控制簇）。pixel 上不同，
 * 信息架构一致。
 */

import type { ReactNode } from "react"
import { RefreshCwIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { formatUnixTime } from "@/lib/format"
import { cn } from "@/lib/utils"

/**
 * 页面顶部工具条：左边一句话说清这页是什么，右边「刷新 + 更新时间」。
 * 右侧还可以塞一个 `actions`（渠道页的「新建渠道」主按钮）：它和刷新按钮
 * 同一行，比塞进正文更早被看到 —— 与 new-api 的页头主按钮位置一致。
 *
 * 七个页面都用同一份，改一次全站一致 —— 之前每页各写一遍，
 * 时间戳的灰阶和按钮的尺寸已经漂过一次了。
 */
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

/**
 * 一个小节：块头（标题 + 可选说明 / 右侧动作）+ 正文。
 *
 * `divided` 默认开：除第一节外都在上面加一条 `border-t`。
 * 用分隔线而不是给每块加框，是同一条「一层纸」规则的结果。
 */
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

/**
 * 一枚读数药丸：标签 + 等宽数字。
 *
 * `tone="danger"` 只给「真的出事了」的读数用（比如失败条数 > 0）。
 * 正常的 0 不要染色 —— 满屏彩色数字等于没有重点。
 */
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

/**
 * 筛选条外框：控制簇（动作左、按钮右）统一的浅底一格。
 *
 * 浅底而不是描边：`DESIGN.md` 不欢迎第三档表面，而 `bg-foreground/[0.03]`
 * 与模型 chip 的 `bg-foreground/[0.06]` 是同一族的半透明前景叠加。
 */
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

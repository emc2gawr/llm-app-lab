/**
 * 控制台版式构件：页头、面板、筛选条、表格外壳、分页器。
 * 页面外壳是平铺的，这些块各自一圈细边框即唯一一层容器（DESIGN.md 禁止纸里套 Card）。
 */

import type { ReactNode } from "react"
import {
  ChevronLeftIcon,
  ChevronRightIcon,
  ChevronsLeftIcon,
  ChevronsRightIcon,
} from "lucide-react"

import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"

/** 表头单元格：统一小写字距 + 浅底。 */
export const TH_CLASS =
  "px-3 py-2 text-left text-[11px] font-medium whitespace-nowrap text-muted-foreground"
/** 表格单元格。数字列自己加 `font-mono tabular-nums text-right`。 */
export const TD_CLASS = "px-3 py-2.5 text-[13px] align-middle"

export function PageHeader({
  title,
  description,
  actions,
}: {
  title: string
  description?: ReactNode
  actions?: ReactNode
}) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0">
        <h2 className="truncate text-[17px] font-medium tracking-tight">{title}</h2>
        {description === undefined ? null : (
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
            {description}
          </p>
        )}
      </div>
      {actions === undefined ? null : (
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
          {actions}
        </div>
      )}
    </div>
  )
}

/** 一块面板；`flush` 用于正文本身就是表格的场合，去掉正文内边距。 */
export function Panel({
  title,
  description,
  actions,
  children,
  flush = false,
  className,
}: {
  title?: ReactNode
  description?: ReactNode
  actions?: ReactNode
  children: ReactNode
  flush?: boolean
  className?: string
}) {
  const hasHeader =
    title !== undefined || description !== undefined || actions !== undefined
  return (
    <section
      className={cn(
        "min-w-0 overflow-hidden rounded-xl border border-border/60 bg-card",
        className
      )}
    >
      {hasHeader ? (
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 px-4 py-3">
          <div className="min-w-0">
            {title === undefined ? null : (
              <h3 className="text-[13px] font-medium tracking-tight">{title}</h3>
            )}
            {description === undefined ? null : (
              <p className="mt-0.5 text-[11px] leading-relaxed text-muted-foreground">
                {description}
              </p>
            )}
          </div>
          {actions === undefined ? null : (
            <div className="flex shrink-0 items-center gap-2">{actions}</div>
          )}
        </header>
      ) : null}
      <div className={flush ? "min-w-0" : "min-w-0 p-4"}>{children}</div>
    </section>
  )
}

/** 筛选条：一整条浅底卡片，内部由调用方排布控件。 */
export function FilterBar({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-2.5 rounded-xl border border-border/60 bg-card/60 p-2.5">
      {children}
    </div>
  )
}

/** 药丸开关（状态 / 类型 / 分组）。 */
export function TogglePill({
  active,
  children,
  onClick,
  title,
}: {
  active: boolean
  children: ReactNode
  onClick: () => void
  title?: string
}) {
  return (
    <button
      type="button"
      title={title}
      onClick={onClick}
      className={cn(
        "inline-flex h-7 items-center gap-1.5 rounded-md border px-2.5 text-[11px] transition-colors",
        active
          ? "border-foreground/20 bg-foreground/[0.06] text-foreground"
          : "border-transparent bg-foreground/[0.03] text-muted-foreground hover:text-foreground"
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          "size-1.5 rounded-full",
          active ? "bg-foreground/60" : "bg-foreground/20"
        )}
      />
      {children}
    </button>
  )
}

/** 表格外壳：卡片边框 + 横向滚动 + 底栏；用原生 `<table>`，不引数据表格库。 */
export function TableShell({
  head,
  children,
  footer,
  empty,
}: {
  head: ReactNode
  children: ReactNode
  footer?: ReactNode
  empty?: ReactNode
}) {
  return (
    <div className="min-w-0 overflow-hidden rounded-xl border border-border/60 bg-card">
      <div className="min-w-0 overflow-x-auto">
        <table className="w-full min-w-[46rem] border-collapse">
          <thead className="bg-foreground/[0.03]">{head}</thead>
          <tbody className="divide-y divide-border/60">{children}</tbody>
        </table>
      </div>
      {empty === undefined ? null : (
        <div className="border-t border-border/60 px-4 py-10 text-center">{empty}</div>
      )}
      {footer === undefined ? null : (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border/60 bg-card/40 px-3 py-2">
          {footer}
        </div>
      )}
    </div>
  )
}

/** 空状态：图标 + 一句话 + 说明。 */
export function EmptyState({
  icon,
  title,
  description,
}: {
  icon: ReactNode
  title: string
  description?: ReactNode
}) {
  return (
    <div className="flex flex-col items-center gap-2">
      <span className="flex size-9 items-center justify-center rounded-full bg-foreground/[0.04] text-muted-foreground">
        {icon}
      </span>
      <p className="text-[13px] font-medium">{title}</p>
      {description === undefined ? null : (
        <p className="max-w-sm text-[11px] leading-relaxed text-muted-foreground">
          {description}
        </p>
      )}
    </div>
  )
}

/** KPI 卡：小标题 + 大数字 + 一句副指标，一行四张。 */
export function StatCard({
  label,
  value,
  hint,
  danger = false,
}: {
  label: string
  value: ReactNode
  hint?: ReactNode
  danger?: boolean
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1 rounded-xl border border-border/60 bg-card px-4 py-3.5">
      <p className="text-[11px] leading-none text-muted-foreground">{label}</p>
      <p
        className={cn(
          "truncate text-[22px] leading-tight font-medium tracking-tight tabular-nums",
          danger && "text-red-600 dark:text-red-400"
        )}
      >
        {value}
      </p>
      {hint === undefined ? null : (
        <p className="truncate text-[11px] leading-relaxed text-muted-foreground">
          {hint}
        </p>
      )}
    </div>
  )
}

/** KPI 卡的一行。窄屏折成两列，再窄一列。 */
export function StatCardRow({ children }: { children: ReactNode }) {
  return (
    <div className="grid min-w-0 gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {children}
    </div>
  )
}

const PAGE_SIZES = [20, 50, 100] as const

/**
 * 分页器：左侧「总计 N 条」，右侧「每页行数 + 翻页按钮」。
 * 游标分页（`before_id`）只能往前翻，所以只给「上一页 / 首页」。
 */
export function Pager({
  total,
  pageSize,
  onPageSizeChange,
  hasPrev,
  hasNext,
  onPrev,
  onNext,
  onFirst,
}: {
  total: number
  pageSize: number
  onPageSizeChange: (size: number) => void
  hasPrev: boolean
  hasNext: boolean
  onPrev: () => void
  onNext: () => void
  onFirst?: () => void
}) {
  return (
    <>
      <p className="text-[11px] text-muted-foreground">
        总计：<span className="font-mono tabular-nums">{total}</span> 条
      </p>
      <div className="flex items-center gap-3">
        <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          每页行数
          <select
            value={pageSize}
            onChange={(event) => {
              onPageSizeChange(Number(event.target.value))
            }}
            className="h-6 rounded-md border border-border/60 bg-transparent px-1 font-mono text-[11px] tabular-nums"
          >
            {PAGE_SIZES.map((size) => (
              <option key={size} value={size}>
                {size}
              </option>
            ))}
          </select>
        </label>
        <div className="flex items-center gap-1">
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-6"
            aria-label="回到最新一页"
            disabled={!hasPrev}
            onClick={onFirst ?? onPrev}
          >
            <ChevronsLeftIcon className="size-3.5" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-6"
            aria-label="上一页"
            disabled={!hasPrev}
            onClick={onPrev}
          >
            <ChevronLeftIcon className="size-3.5" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-6"
            aria-label="下一页"
            disabled={!hasNext}
            onClick={onNext}
          >
            <ChevronRightIcon className="size-3.5" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-6"
            aria-label="更早的记录"
            disabled={!hasNext}
            onClick={onNext}
          >
            <ChevronsRightIcon className="size-3.5" />
          </Button>
        </div>
      </div>
    </>
  )
}

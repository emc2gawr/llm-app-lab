/** 设置弹窗的排版原语（纯展示，不放 hook）：只有一档表面 `paper` 与一档淡底 `field`，行间用父容器 `divide-y`。 */

import * as React from "react"

import { cn } from "cn"

/** 一组设置项：小标题 + 说明 + `divide-y` 行容器；`note` 画在小标题右侧。 */
export function SettingsGroup({
  title,
  description,
  note,
  children,
  className,
}: {
  title: string
  description?: string
  note?: React.ReactNode
  children: React.ReactNode
  className?: string
}) {
  return (
    <section className={cn("min-w-0", className)}>
      <header className="flex items-baseline justify-between gap-3">
        <h3 className="text-[13.5px] font-medium tracking-tight">{title}</h3>
        {note ? <span className="shrink-0">{note}</span> : null}
      </header>
      {description ? (
        <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
          {description}
        </p>
      ) : null}
      <div className="mt-2 divide-y divide-border/60 border-border/60 border-t">
        {children}
      </div>
    </section>
  )
}

/** 一行设置：左标题 + 说明，右控件；`align="start"` 用于右侧是整块内容时。 */
export function SettingsRow({
  label,
  description,
  children,
  align = "center",
  className,
}: {
  label: string
  description?: React.ReactNode
  children?: React.ReactNode
  align?: "center" | "start"
  className?: string
}) {
  return (
    <div
      className={cn(
        "flex min-w-0 gap-6 py-3",
        align === "center" ? "items-center" : "items-start",
        className
      )}
    >
      <div className="min-w-0 flex-1">
        <p className="text-[13px] leading-snug">{label}</p>
        {description ? (
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
            {description}
          </p>
        ) : null}
      </div>
      {children ? (
        <div className="flex shrink-0 items-center gap-2">{children}</div>
      ) : null}
    </div>
  )
}

/** 一行说明/警示；`tone` 三种，对应「颜色只标状态」。 */
export function SettingsNote({
  tone = "muted",
  children,
  className,
}: {
  tone?: "muted" | "warning" | "success"
  children: React.ReactNode
  className?: string
}) {
  const toneClass =
    tone === "warning"
      ? "text-red-600 dark:text-red-400"
      : tone === "success"
        ? "text-emerald-600 dark:text-emerald-400"
        : "text-muted-foreground"

  return (
    <p className={cn("text-xs leading-relaxed", toneClass, className)}>
      {children}
    </p>
  )
}

/** 状态点：确认配好才绿、确认缺失才红；`state="unknown"` 返回 `null`，不画灰点（会被读成「已配置但有问题」）。 */
export function StatusDot({
  state,
  label,
}: {
  state: "ok" | "missing" | "unknown"
  label?: string
}) {
  if (state === "unknown") {
    return null
  }
  return (
    <span
      className="inline-flex items-center gap-1.5"
      title={label ?? (state === "ok" ? "已配置" : "未配置")}
    >
      <span
        aria-hidden
        className={cn(
          "size-1.5 shrink-0 rounded-full",
          state === "ok" ? "bg-emerald-500" : "bg-red-500"
        )}
      />
      <span className="sr-only">{label ?? (state === "ok" ? "已配置" : "未配置")}</span>
    </span>
  )
}

/** 分区页头：标题 + 一句说明；内容区滚动时不吸顶。 */
export function SettingsPageHeader({
  title,
  description,
}: {
  title: string
  description?: string
}) {
  return (
    <header className="min-w-0">
      <h2 className="text-[15px] font-medium tracking-tight">{title}</h2>
      {description ? (
        <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
          {description}
        </p>
      ) : null}
    </header>
  )
}

/** 分组间距容器：整页所有分组都用它包，避免各自手写 `mt-6`。 */
export function SettingsStack({
  children,
  className,
}: {
  children: React.ReactNode
  className?: string
}) {
  return (
    <div className={cn("flex min-w-0 flex-col gap-6", className)}>
      {children}
    </div>
  )
}

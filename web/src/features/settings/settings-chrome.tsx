/**
 * 设置弹窗的排版原语 —— **纯展示，不放 hook**。
 *
 * 为什么单独一个文件：这个仓的 oxlint 开了
 * `react-refresh/only-export-components`，一个文件里同时导出组件和 hook
 * 会新增 warning，而基线是 10 warnings / 0 errors，新增即回归。所以
 * 排版组件集中在这里，数据逻辑全在各自的 `use-*.ts` 里。
 *
 * 视觉全部落到 `web/DESIGN.md` 那套语言里：
 * - 只有一档表面（`paper`）与一档淡底（`field`），不做第三种底色；
 * - 字重用 `font-medium` + 字号分级，绝不用 `font-semibold` 拉层级；
 * - 颜色只标状态（绿=成功、红=失败、蓝=进行中），其余走前景透明度阶；
 * - 圆角只有 `rounded-full` / `rounded-2xl` / `rounded-xl` / `rounded-lg` 四档。
 *
 * 行的结构照 unsloth 的设置弹窗：左边标题 + 说明小字，右边控件，
 * 上下留白靠 `py-3`，行之间用父容器的 `divide-y`，不每行一个卡片。
 */

import * as React from "react"

import { cn } from "cn"

/**
 * 一组设置项：小标题 + 说明 + 一个 `divide-y` 的行容器。
 *
 * `note` 画在小标题右侧（比如「库里有 3 份文档是旧模型算的」这种状态），
 * 不放底部：用户扫的时候眼睛在标题行，警示必须在同一行。
 */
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

/**
 * 一行设置：左标题 + 说明，右控件。
 *
 * `align="start"` 用于右侧是「一块内容」（模型列表、折叠面板）而不是
 * 单行控件时 —— 那时垂直居中对齐会让左侧标题飘在中间，读起来断线。
 */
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

/**
 * 一行说明/警示。`tone` 只有三种，对应「颜色只标状态」那条纪律。
 */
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

/**
 * 状态点 —— 两档，缺一档就不画（`state="unknown"` 返回 `null`）。
 *
 * 照 DSH 的语义：**确认配好了**才绿、**确认缺失**才红，不确定时既不绿也不红。
 * 拿不到信息就画个灰点，会让用户以为「已配置但有问题」，比不画更糟。
 */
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

/**
 * 分区页头：标题 + 一句说明。内容区滚动时它不吸顶（整页一起滚）。
 */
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

/**
 * 内容区里的一组「小节之间的间距」。整页所有分组都用它包，间距才不会
 * 靠每个人记得手写 `mt-6`。
 */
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

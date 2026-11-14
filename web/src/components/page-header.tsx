/**
 * 页面级标题区：标题 + 一句话描述 + 右侧动作区。
 *
 * 为什么不做成 Panel：Panel 是"一块数据/一个工具面板"，而这里是页面的
 * 框架层。给标题套一个边框会让每个页面顶部多一条与内容无关的线。
 *
 * 字重分级照 assistant-ui `EmptyStateGreeting` 的做法：标题只到
 * font-medium + tracking-tight，靠字号（而不是粗体）建立层级。
 * 原来 `font-semibold` 在 18px 上会把小标题压成一块黑，整页看很吵。
 */

import { cn } from "cn"

type PageHeaderProps = {
  title: string
  description?: string
  /** 右侧动作区，通常放一个主按钮 + 一个次要按钮。 */
  actions?: React.ReactNode
  className?: string
}

export function PageHeader({
  title,
  description,
  actions,
  className,
}: PageHeaderProps) {
  return (
    <div
      className={cn(
        // flex-wrap + gap：窄屏下动作区自动换到下一行，不会把标题挤变形。
        "flex flex-wrap items-end justify-between gap-3",
        className
      )}
    >
      <div className="flex min-w-0 flex-col gap-1">
        <h1 className="font-medium text-xl tracking-tight">{title}</h1>
        {description ? (
          <p className="text-muted-foreground text-[13px]">{description}</p>
        ) : null}
      </div>
      {actions ? (
        <div className="flex shrink-0 flex-wrap items-center gap-1.5">
          {actions}
        </div>
      ) : null}
    </div>
  )
}

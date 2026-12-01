/** 页面级标题区：标题 + 一句话描述 + 右侧动作区；不套 Panel —— 给标题加边框会让每页顶部多一条与内容无关的线。 */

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

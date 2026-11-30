import type { ReactNode } from "react"

import { cn } from "cn"

/**
 * 本地状态标签。不用 shadcn 的 `Badge`：`secondary` / `outline` 会引入第三种
 * 底色和第二条边线，和本仓「一层纸 + 两档表面」的规则打架。这里的 chip 只有
 * `bg-foreground/[0.06]` 一档。
 *
 * 原先是 `settings/providers-section.tsx` 的私有组件；控制台渠道页也要用同一
 * 形状的 chip，所以挪到共享层（形状一字未改，设置页视觉零变化）。
 */
export function Chip({
  tone = "neutral",
  className,
  title,
  children,
}: {
  tone?: "neutral" | "success" | "danger"
  className?: string
  title?: string
  children: ReactNode
}) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex h-5 shrink-0 items-center gap-1 rounded-full px-2 text-[11px] leading-none font-medium",
        tone === "neutral" && "bg-foreground/[0.06] text-muted-foreground",
        tone === "success" && "bg-emerald-500/[0.08] text-emerald-500",
        tone === "danger" &&
          "bg-red-500/[0.06] text-red-600 dark:text-red-400",
        className
      )}
    >
      {children}
    </span>
  )
}

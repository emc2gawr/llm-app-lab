import type { ReactNode } from "react"

import { cn } from "cn"

/** 本地状态标签：不用 shadcn `Badge`，只有 `bg-foreground/[0.06]` 一档底色，不引入第二条边线。 */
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

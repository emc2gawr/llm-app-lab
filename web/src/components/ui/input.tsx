import * as React from "react"
import { cn } from "cn"

/**
 * 单行输入框。
 *
 * UPSTREAM NOTE（本项目重写过样式，逻辑未变）：
 * - 表面改成 assistant-ui 的 `field` 配方：`bg-foreground/[0.04]`，**边框去掉**，
 *   聚焦时才描一圈 `ring`。原来 `border-input` + 一直存在的边框，在表单密集的
 *   设置页里会织出一张网格线，读起来像表格而不是表单。
 * - 圆角 `rounded-lg` 改成 `rounded-xl`（内嵌块那一档）。
 * - 聚焦环从 `ring-3 ring-ring/50` 收到 `ring-2 ring-foreground/15`：
 *   原来那圈太亮，跟输入框的实际重要性不匹配。
 */
function Input({ className, type, ...props }: React.ComponentProps<"input">) {
  return (
    <input
      type={type}
      data-slot="input"
      className={cn(
        "h-8 w-full min-w-0 rounded-xl border border-transparent bg-foreground/[0.04] px-2.5 py-1 text-base transition-colors outline-none file:inline-flex file:h-6 file:border-0 file:bg-transparent file:text-sm file:font-medium file:text-foreground placeholder:text-muted-foreground/70 hover:bg-foreground/[0.06] focus-visible:bg-background focus-visible:ring-2 focus-visible:ring-foreground/15 disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50 aria-invalid:bg-destructive/[0.06] aria-invalid:ring-2 aria-invalid:ring-destructive/25 md:text-sm dark:bg-foreground/[0.06] dark:hover:bg-foreground/[0.08] dark:focus-visible:bg-background",
        className
      )}
      {...props}
    />
  )
}

export { Input }

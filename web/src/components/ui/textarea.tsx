import * as React from "react"
import { cn } from "cn"

/**
 * 多行输入框。
 *
 * UPSTREAM NOTE（本项目重写过样式，逻辑未变）：
 * 与 `Input` 同一套 `field` 表面：无边框淡底、聚焦时加 ring。
 * 唯一区别是内边距各自分配（多行需要上下对称的 `py-2`）。
 * 对话页那个药丸输入框会用自己的 `className` 把底色和圆角全盖掉，
 * 这里改的是**表单里**的多行输入（检索框、参数 JSON 等）。
 */
function Textarea({ className, ...props }: React.ComponentProps<"textarea">) {
  return (
    <textarea
      data-slot="textarea"
      className={cn(
        "flex field-sizing-content min-h-16 w-full rounded-xl border border-transparent bg-foreground/[0.04] px-2.5 py-2 text-base transition-colors outline-none placeholder:text-muted-foreground/70 hover:bg-foreground/[0.06] focus-visible:bg-background focus-visible:ring-2 focus-visible:ring-foreground/15 disabled:cursor-not-allowed disabled:opacity-50 aria-invalid:bg-destructive/[0.06] aria-invalid:ring-2 aria-invalid:ring-destructive/25 md:text-sm dark:bg-foreground/[0.06] dark:hover:bg-foreground/[0.08] dark:focus-visible:bg-background",
        className
      )}
      {...props}
    />
  )
}

export { Textarea }

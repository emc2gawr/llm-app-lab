import * as React from "react"
import { cva, type VariantProps } from "class-variance-authority"
import { cn } from "cn"
import { Slot } from "radix-ui"

/**
 * 徽标。
 *
 * UPSTREAM NOTE（本项目重写过样式，逻辑未变）：
 * - 高度从 `h-5` 改成 `h-5`（不变），但字号从 `text-xs`（12px）降到 `text-[11px]`，
 *   并加 `tabular-nums`。这套 UI 里 badge 大量用于显示数字（命中数、文档数、
 *   轮次号），12px 的等宽数字在小尺寸下会和中文混排错位。
 * - 圆角 `rounded-4xl` 改成 `rounded-full`：与按钮统一成药丸。
 * - `outline` variant 的 hover 从 `bg-muted` 改成 `bg-foreground/[0.04]`，
 *   与全站「填充只用前景透明度」的规则一致（`--muted` 只给文字）。
 * - `default` variant 保留 `bg-primary`：这是唯一该用主色填充的徽标
 *   （用于"当前"/"选中"这类真强调）。
 */
const badgeVariants = cva(
  "group/badge inline-flex h-5 w-fit shrink-0 items-center justify-center gap-1 overflow-hidden rounded-full border border-transparent px-2 py-0.5 text-[11px] font-medium tabular-nums whitespace-nowrap transition-colors focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 has-data-[icon=inline-end]:pr-1.5 has-data-[icon=inline-start]:pl-1.5 aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40 [&>svg]:pointer-events-none [&>svg]:size-3!",
  {
    variants: {
      variant: {
        default: "bg-primary text-primary-foreground [a]:hover:bg-primary/80",
        secondary:
          "bg-secondary text-secondary-foreground [a]:hover:bg-secondary/80",
        destructive:
          "bg-destructive/10 text-destructive focus-visible:ring-destructive/20 dark:bg-destructive/20 dark:focus-visible:ring-destructive/40 [a]:hover:bg-destructive/20",
        outline:
          "border-border text-foreground [a]:hover:bg-foreground/[0.04] [a]:hover:text-muted-foreground",
        ghost:
          "hover:bg-foreground/[0.06] hover:text-muted-foreground dark:hover:bg-foreground/[0.08]",
        link: "text-primary underline-offset-4 hover:underline",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  }
)

function Badge({
  className,
  variant = "default",
  asChild = false,
  ...props
}: React.ComponentProps<"span"> &
  VariantProps<typeof badgeVariants> & { asChild?: boolean }) {
  const Comp = asChild ? Slot.Root : "span"

  return (
    <Comp
      data-slot="badge"
      data-variant={variant}
      className={cn(badgeVariants({ variant }), className)}
      {...props}
    />
  )
}

export { Badge, badgeVariants }

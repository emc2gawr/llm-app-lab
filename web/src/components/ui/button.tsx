import * as React from "react"
import { cva, type VariantProps } from "class-variance-authority"
import { cn } from "cn"
import { Slot } from "radix-ui"

/**
 * 按钮。
 *
 * UPSTREAM NOTE（本项目重写过样式，逻辑未变）：
 * - 基础类从 `rounded-lg` 改成 `rounded-full`：这套设计里按钮、徽标、开关、
 *   建议胶囊统一是药丸形，方角只留给容器。**所有尺寸变体也要是药丸** ——
 *   原来 `xs`/`sm`/`icon-xs`/`icon-sm` 各自带一个
 *   `rounded-[min(var(--radius-md),Npx)]`，只改基础类的话小按钮还是方角，
 *   所以那四处被删掉了（连同 `in-data-[slot=button-group]:rounded-lg`，
 *   本项目没有 button-group）。
 * - `transition-all` 改成 `transition-colors`：按钮上唯一会变的是颜色。
 * - 按下反馈从 `active:translate-y-px` 改成 `active:scale-[0.98]`。
 *   位移会让按钮里的文字跟着抖一下；缩放只动盒子，观感更稳。
 *   保留 `not-aria-[haspopup]` 守卫：带弹层的按钮按下时不该缩，否则
 *   和它弹出来的菜单脱节。
 * - `ghost`/`outline` 的 `hover:bg-muted` 改成前景透明度。`--muted` 在这套
 *   设计里只给文字颜色用（见 DESIGN.md 规则 2），拿它做填充会在浅色主题下
 *   变成一块灰底，和页面背景的关系说不清。
 * - 横向内边距 `px-2.5` 提到 `px-3`：药丸形两端是圆弧，同样的内边距看起来
 *   比方角更挤。
 */
const buttonVariants = cva(
  "group/button inline-flex shrink-0 items-center justify-center rounded-full border border-transparent bg-clip-padding text-sm font-medium whitespace-nowrap transition-colors outline-none select-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 active:not-aria-[haspopup]:scale-[0.98] disabled:pointer-events-none disabled:opacity-50 aria-invalid:border-destructive aria-invalid:ring-3 aria-invalid:ring-destructive/20 dark:aria-invalid:border-destructive/50 dark:aria-invalid:ring-destructive/40 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default: "bg-primary text-primary-foreground hover:bg-primary/80",
        outline:
          "border-border bg-background hover:bg-foreground/[0.04] hover:text-foreground aria-expanded:bg-foreground/[0.04] aria-expanded:text-foreground dark:border-input dark:bg-input/30 dark:hover:bg-input/50",
        secondary:
          "bg-secondary text-secondary-foreground hover:bg-[color-mix(in_oklch,var(--secondary),var(--foreground)_5%)] aria-expanded:bg-secondary aria-expanded:text-secondary-foreground",
        ghost:
          "hover:bg-foreground/[0.06] hover:text-foreground aria-expanded:bg-foreground/[0.06] aria-expanded:text-foreground dark:hover:bg-foreground/[0.08]",
        destructive:
          "bg-destructive/10 text-destructive hover:bg-destructive/20 focus-visible:border-destructive/40 focus-visible:ring-destructive/20 dark:bg-destructive/20 dark:hover:bg-destructive/30 dark:focus-visible:ring-destructive/40",
        link: "text-primary underline-offset-4 hover:underline",
      },
      size: {
        default:
          "h-8 gap-1.5 px-3 has-data-[icon=inline-end]:pr-2.5 has-data-[icon=inline-start]:pl-2.5",
        xs: "h-6 gap-1 px-2.5 text-xs has-data-[icon=inline-end]:pr-2 has-data-[icon=inline-start]:pl-2 [&_svg:not([class*='size-'])]:size-3",
        sm: "h-7 gap-1 px-3 text-[0.8rem] has-data-[icon=inline-end]:pr-2.5 has-data-[icon=inline-start]:pl-2.5 [&_svg:not([class*='size-'])]:size-3.5",
        lg: "h-9 gap-1.5 px-4 has-data-[icon=inline-end]:pr-3 has-data-[icon=inline-start]:pl-3",
        icon: "size-8",
        "icon-xs": "size-6 [&_svg:not([class*='size-'])]:size-3",
        "icon-sm": "size-7",
        "icon-lg": "size-9",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  }
)

function Button({
  className,
  variant = "default",
  size = "default",
  asChild = false,
  ...props
}: React.ComponentProps<"button"> &
  VariantProps<typeof buttonVariants> & {
    asChild?: boolean
  }) {
  const Comp = asChild ? Slot.Root : "button"

  return (
    <Comp
      data-slot="button"
      data-variant={variant}
      data-size={size}
      className={cn(buttonVariants({ variant, size, className }))}
      {...props}
    />
  )
}

export { Button, buttonVariants }

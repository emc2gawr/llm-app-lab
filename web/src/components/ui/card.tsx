import * as React from "react"
import { cn } from "cn"

/**
 * 卡片。
 *
 * UPSTREAM NOTE（本项目重写过样式，逻辑未变）：
 * - 原来用 `ring-1 ring-foreground/10` 做描边，改成 `border border-border/60`：
 *   ring 是 box-shadow，`overflow-hidden` + 子元素贴边时会被裁掉一角，
 *   而且和本项目其它容器（`Panel` 的 `paper`）画的不是同一条线。
 * - 圆角 `rounded-xl` → `rounded-2xl`，和 `Panel` 同一档。
 * - 背景 `bg-card` → `bg-background`。浅色主题下 `--card` 是纯白、`--background`
 *   是近白，卡片落在背景上几乎不可见，只靠描边分层；深色下 `--popover` 更贴。
 *   真正的分区靠 `Panel`（一层纸），`Card` 只作零散容器兜底。
 * - `CardTitle` 去掉 `font-heading`、`text-base` → `text-[13.5px] tracking-tight`。
 * - `CardDescription` `text-sm` → `text-xs`。
 * - `CardFooter` 的 `bg-muted/50` → `bg-foreground/[0.02]`，边线加 `/60`。
 *   注意：本项目**没有** `font-heading` 这个 utility（index.css 只装了
 *   geist variable），原来那一行等于没生效，删掉纯属清理。
 */

function Card({
  className,
  size = "default",
  ...props
}: React.ComponentProps<"div"> & { size?: "default" | "sm" }) {
  return (
    <div
      data-slot="card"
      data-size={size}
      className={cn(
        "group/card flex flex-col gap-(--card-spacing) overflow-hidden rounded-2xl border border-border/60 bg-background py-(--card-spacing) text-[13px] text-card-foreground dark:bg-popover [--card-spacing:--spacing(4)] has-data-[slot=card-footer]:pb-0 has-[>img:first-child]:pt-0 data-[size=sm]:[--card-spacing:--spacing(3)] data-[size=sm]:has-data-[slot=card-footer]:pb-0 *:[img:first-child]:rounded-t-2xl *:[img:last-child]:rounded-b-2xl",
        className
      )}
      {...props}
    />
  )
}

function CardHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="card-header"
      className={cn(
        "group/card-header @container/card-header grid auto-rows-min items-start gap-1 px-(--card-spacing) has-data-[slot=card-action]:grid-cols-[1fr_auto] has-data-[slot=card-description]:grid-rows-[auto_auto]",
        className
      )}
      {...props}
    />
  )
}

function CardTitle({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="card-title"
      className={cn(
        "text-[13.5px] leading-snug font-medium tracking-tight group-data-[size=sm]/card:text-[13px]",
        className
      )}
      {...props}
    />
  )
}

function CardDescription({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="card-description"
      className={cn("text-muted-foreground text-xs", className)}
      {...props}
    />
  )
}

function CardAction({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="card-action"
      className={cn(
        "col-start-2 row-span-2 row-start-1 self-start justify-self-end",
        className
      )}
      {...props}
    />
  )
}

function CardContent({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="card-content"
      className={cn("px-(--card-spacing)", className)}
      {...props}
    />
  )
}

function CardFooter({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="card-footer"
      className={cn(
        "flex items-center rounded-b-2xl border-t border-border/60 bg-foreground/[0.02] p-(--card-spacing)",
        className
      )}
      {...props}
    />
  )
}

export {
  Card,
  CardHeader,
  CardFooter,
  CardTitle,
  CardAction,
  CardDescription,
  CardContent,
}

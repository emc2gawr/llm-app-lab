import * as React from "react"
import { cva, type VariantProps } from "class-variance-authority"
import { cn } from "cn"

/**
 * 提示条。
 *
 * UPSTREAM NOTE（本项目重写过样式，逻辑未变）：
 * - 去掉了一直存在的 `border`。assistant-ui 的 `ErrorState` 是「淡色底、无边框、
 *   大圆角」，边框会让提示条和它旁边的 `Panel` 抢轮廓线。错误状态靠底色和
 *   红色文字区分就够了。
 * - 圆角 `rounded-lg` → `rounded-2xl`（容器那一档）。
 * - `default` variant 的底色从 `bg-card` 改成 `bg-foreground/[0.04]`：
 *   `bg-card` 在浅色下是纯白，在 `bg-background` 上完全不可见（白底白条）。
 * - `destructive` 用 `bg-red-500/[0.06]`（与 `state.tsx` 的 `StateError` 同一配方），
 *   而不是 `bg-card` + 红字 —— 那样只有文字是红的，整块区域看起来像普通提示。
 * - 字号从 `text-sm` 降到 `text-[13px]`，与全站正文一致。
 */
const alertVariants = cva(
  "group/alert relative grid w-full gap-1 rounded-2xl px-3.5 py-2.5 text-left text-[13px] has-data-[slot=alert-action]:relative has-data-[slot=alert-action]:pr-18 has-[>svg]:grid-cols-[auto_1fr] has-[>svg]:gap-x-2 *:[svg]:row-span-2 *:[svg]:translate-y-0.5 *:[svg]:text-current *:[svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default:
          "bg-foreground/[0.04] text-foreground dark:bg-foreground/[0.06]",
        destructive:
          "bg-red-500/[0.06] text-red-600 dark:bg-red-500/10 dark:text-red-400 *:data-[slot=alert-description]:text-red-600/70 dark:*:data-[slot=alert-description]:text-red-400/70 *:[svg]:text-current",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  }
)

function Alert({
  className,
  variant,
  ...props
}: React.ComponentProps<"div"> & VariantProps<typeof alertVariants>) {
  return (
    <div
      data-slot="alert"
      role="alert"
      className={cn(alertVariants({ variant }), className)}
      {...props}
    />
  )
}

function AlertTitle({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="alert-title"
      className={cn(
        "font-medium group-has-[>svg]/alert:col-start-2 [&_a]:underline [&_a]:underline-offset-3 [&_a]:hover:text-foreground",
        className
      )}
      {...props}
    />
  )
}

function AlertDescription({
  className,
  ...props
}: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="alert-description"
      className={cn(
        "text-balance text-muted-foreground text-xs leading-relaxed md:text-pretty [&_a]:underline [&_a]:underline-offset-3 [&_a]:hover:text-foreground [&_p:not(:last-child)]:mb-3",
        className
      )}
      {...props}
    />
  )
}

function AlertAction({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="alert-action"
      className={cn("absolute top-2.5 right-2.5", className)}
      {...props}
    />
  )
}

export { Alert, AlertTitle, AlertDescription, AlertAction }

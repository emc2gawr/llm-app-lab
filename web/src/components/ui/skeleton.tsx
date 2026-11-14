import { cn } from "cn"

/**
 * 骨架屏。
 *
 * UPSTREAM NOTE（本项目重写过样式，逻辑未变）：
 * 底色从 `bg-muted` 改成 `bg-foreground/[0.06]`。`--muted` 在这套设计里
 * 只给文字用；用 `bg-muted` 做骨架会让占位块比周围任何真实表面都更亮，
 * 加载时整块区域反而更抢眼。默认圆角从 `rounded-md` 提到 `rounded-lg`，
 * 与列表行（`rounded-xl`）的视觉重量接近。
 */
function Skeleton({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="skeleton"
      className={cn(
        "animate-pulse rounded-lg bg-foreground/[0.06] dark:bg-foreground/[0.08]",
        className
      )}
      {...props}
    />
  )
}

export { Skeleton }

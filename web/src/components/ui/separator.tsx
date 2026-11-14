import * as React from "react"
import { cn } from "cn"
import { Separator as SeparatorPrimitive } from "radix-ui"

/**
 * 分隔线。
 *
 * UPSTREAM NOTE（本项目重写过样式，逻辑未变）：
 * `bg-border` 改成 `bg-border/60`。全站容器描边都是 `border-border/60`
 * （assistant-ui 的 `paper` 配方），分隔线如果比容器描边更深，页面里
 * 每条分隔线都会比它所在容器的轮廓更显眼，正好反了 —— 分隔线该更淡。
 */
function Separator({
  className,
  orientation = "horizontal",
  decorative = true,
  ...props
}: React.ComponentProps<typeof SeparatorPrimitive.Root>) {
  return (
    <SeparatorPrimitive.Root
      data-slot="separator"
      decorative={decorative}
      orientation={orientation}
      className={cn(
        "shrink-0 bg-border/60 data-horizontal:h-px data-horizontal:w-full data-vertical:w-px data-vertical:self-stretch",
        className
      )}
      {...props}
    />
  )
}

export { Separator }

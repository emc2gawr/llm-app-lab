import type { ReactNode } from "react"

import { paper } from "@/components/assistant-ui/elements/surfaces"
import { cn } from "@/lib/utils"

/**
 * 控制台一页的容器：一张纸 + 标题行 + 说明区。
 *
 * 照 `web/DESIGN.md` 规则 1「一层纸，不做双层容器」：纸就是容器本身
 * （`paper` 配方 + `rounded-2xl`），里面**不再套** Card 或第二个带 border 的圆角块。
 * 标题用 `font-medium` 而不是 semibold/bold —— 这套语言的层级靠字号与颜色深浅。
 *
 * 为什么抽成组件而不是七页各写一遍：P1 每页都要往这张纸里填内容，骨架一改就得
 * 改七处；标题行/内边距这种「对齐全靠抄」的东西最容易漂。
 */
export function ConsolePage({
  title,
  hint,
  children,
}: {
  title: string
  /** 右上角的状态提示（P0 期统一是「P1 接入数据」）。 */
  hint?: string
  children: ReactNode
}) {
  return (
    <section className={cn(paper, "min-w-0 rounded-2xl")}>
      <div className="flex items-baseline justify-between gap-3 px-4 pt-3.5">
        <h2 className="font-medium text-[15px] tracking-tight">{title}</h2>
        {hint === undefined ? null : (
          <span className="shrink-0 text-muted-foreground text-xs">{hint}</span>
        )}
      </div>
      <div className="px-4 pt-3 pb-4 text-[13px] text-muted-foreground leading-relaxed">
        {children}
      </div>
    </section>
  )
}

import type { ReactNode } from "react"

/**
 * 控制台一页的容器：标题行 + 内容，**不套外框**。
 *
 * 理由：侧栏已经把内容区从外壳里分了出来，再给整页套一个圆角边框就是「框中框」。
 * 与 `web/DESIGN.md` 规则 1 也不冲突 —— 那张「纸」属于聊天页的单栏阅读流；
 * 管理台走的是 new-api 那种「平铺 + 细分隔线」的版式（用户 2026-12-01 明确要求）。
 * 块与块之间统一用 `border-t border-border/60` 分，各页自己画。
 *
 * 标题用 `font-medium` 而不是 semibold/bold —— 这套语言的层级靠字号与颜色深浅。
 */
export function ConsolePage({
  title,
  hint,
  children,
}: {
  title: string
  /** 右上角的状态提示。 */
  hint?: string
  children: ReactNode
}) {
  return (
    <section className="min-w-0">
      <div className="flex items-baseline justify-between gap-3">
        <h2 className="font-medium text-[15px] tracking-tight">{title}</h2>
        {hint === undefined ? null : (
          <span className="shrink-0 text-muted-foreground text-xs">{hint}</span>
        )}
      </div>
      <div className="pt-4 text-[13px] text-muted-foreground leading-relaxed">
        {children}
      </div>
    </section>
  )
}

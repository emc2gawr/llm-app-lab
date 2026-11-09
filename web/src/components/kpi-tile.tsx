/**
 * KPI 卡片。
 *
 * 容器仍用 `FramePanel`（本项目硬规则：内容区只有一种容器家族），
 * 所以这个组件不是一个"卡片"，而是"一个 Frame 里的一格数字" ——
 * 调用方负责用 `PanelGroup` 把它们摆成一排。
 *
 * 为什么不用 shadcn Card：ReUI 规则要求一个屏幕只用一种容器家族，
 * 混用会让圆角、边框、内边距三处都对不上。
 */

import { cn } from "cn"

type KpiTileProps = {
  label: string
  /** 主数值。已经格式化好的字符串（数字格式化由 lib/format 负责）。 */
  value: React.ReactNode
  /** 数值单位或后缀，例如 "USD" / "ms"。 */
  unit?: string
  /** 一行补充说明，例如 "重启后归零"。 */
  hint?: React.ReactNode
  /** 行内前置图标。 */
  icon?: React.ReactNode
  className?: string
}

export function KpiTile({
  label,
  value,
  unit,
  hint,
  icon,
  className,
}: KpiTileProps) {
  return (
    <div className={cn("flex min-w-0 flex-col gap-1", className)}>
      <div className="flex items-center gap-1.5 text-muted-foreground text-xs">
        {icon}
        <span className="truncate">{label}</span>
      </div>
      <div className="flex items-baseline gap-1">
        <span className="font-semibold text-2xl tabular-nums tracking-tight">
          {value}
        </span>
        {unit ? (
          <span className="text-muted-foreground text-xs">{unit}</span>
        ) : null}
      </div>
      {hint ? (
        <div className="text-muted-foreground text-xs">{hint}</div>
      ) : null}
    </div>
  )
}

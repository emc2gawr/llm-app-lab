/**
 * 模型选择器，对话页与问答页共用：加载中禁用，清单失败只留「默认模型」一项（请求照常能发）。
 */

import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { DEFAULT_MODEL_VALUE, type ModelCatalogState } from "@/features/chat/use-model-catalog"
import { cn } from "cn"

export function ModelPicker({
  catalog,
  selected,
  onSelect,
  label = "选择模型",
  chip = false,
  className,
}: {
  catalog: ModelCatalogState
  selected: string
  onSelect: (next: string) => void
  /** 无障碍名。两页都叫「选择模型」也行，但问答页叫「回答模型」更贴切。 */
  label?: string
  /** 窄版观感：无填充底、`h-7`、12px、前置状态点。对话页用。 */
  chip?: boolean
  className?: string
}) {
  const disabled = catalog.phase === "loading"
  // 选中项可能已从清单消失（provider 被删），用哨兵值兜住，保证值始终合法。
  const value =
    selected &&
    catalog.phase === "ready" &&
    catalog.models.some((item) => item.id === selected)
      ? selected
      : DEFAULT_MODEL_VALUE

  // 状态点只有两档：能选（蓝）/ 取不到清单（红）；加载中由 disabled 态表达。
  const dotClass =
    catalog.phase === "error"
      ? "bg-red-600 dark:bg-red-400"
      : "bg-blue-500 dark:bg-blue-400"

  // 高度必须走 size="sm"：data-[size=default]:h-8 的权重高于裸 .h-7，className 压不掉。
  return (
    <Select value={value} onValueChange={onSelect} disabled={disabled}>
      <SelectTrigger
        size={chip ? "sm" : "default"}
        className={cn(
          // 只补 SelectTrigger 不知道的：宽度上限、字号、更小的 chevron。
          "max-w-56 gap-1.5 text-[12.5px] [&_svg]:size-3",
          // chip 档：去掉药丸填充底，改成悬停才浮出的一截文字。
          chip &&
            "gap-1.5 rounded-full border-transparent bg-transparent px-2 text-[12px] hover:bg-foreground/[0.06] focus-visible:bg-transparent focus-visible:ring-0 dark:bg-transparent dark:hover:bg-foreground/[0.09]",
          className
        )}
        aria-label={label}
        title={label}
      >
        {chip ? (
          <span
            aria-hidden="true"
            className={cn("size-2 shrink-0 rounded-full", dotClass)}
          />
        ) : null}
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {/* 空清单时不能说「默认模型」：现在根本没有默认模型可回退，
            说「还没配置」才是实话，也顺手告诉用户下一步去哪。见 chat-page 的提示条。 */}
        <SelectItem value={DEFAULT_MODEL_VALUE}>
          {catalog.phase === "ready" && catalog.models.length === 0
            ? "还没配置模型"
            : "默认模型"}
        </SelectItem>
        {catalog.phase === "ready"
          ? catalog.models.map((item) => (
              <SelectItem key={item.id} value={item.id}>
                {item.id}
              </SelectItem>
            ))
          : null}
      </SelectContent>
    </Select>
  )
}

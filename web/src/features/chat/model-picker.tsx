/**
 * 模型选择器。对话页与问答页共用。
 *
 * 为什么从 `chat-page.tsx` 抽出来单独一个文件：
 * 1. 问答页也要它（`/v1/ask` 的 `model` 参数），复制一份就必然出现「一个改了
 *    另一个没改」；
 * 2. 本仓 oxlint 开了 `react-refresh/only-export-components`，组件与 hook
 *    同文件导出会新增 warning（基线 6 条全是第三方文件的，新增即回归）。
 *    所以「能导出 hook 的文件不放组件」，这个文件只放组件。
 *
 * 三种状态都在同一个尺寸里：加载中是禁用态，失败时只有「默认模型」一项可选
 * （请求照常能发），成功时列出全部模型。
 *
 * 为什么不在这里做「分组 + 搜索」：模型少的时候搜索框比列表还占地方，
 * 而 `Select` 自带键盘导航与类型前跳。真到几十个再加。
 */

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import {
  DEFAULT_MODEL_VALUE,
  type ModelCatalogState,
} from "@/features/chat/use-model-catalog"

export function ModelPicker({
  catalog,
  selected,
  onSelect,
  label = "选择模型",
  className,
}: {
  catalog: ModelCatalogState
  selected: string
  onSelect: (next: string) => void
  /** 无障碍名。两页都叫「选择模型」也行，但问答页叫「回答模型」更贴切。 */
  label?: string
  className?: string
}) {
  const disabled = catalog.phase === "loading"
  // 选中项可能已经从清单里消失（provider 被删了），此时 Select 会显示空白。
  // 用哨兵值兜住，保证任何时候都有一个合法值。
  const value =
    selected &&
    catalog.phase === "ready" &&
    catalog.models.some((item) => item.id === selected)
      ? selected
      : DEFAULT_MODEL_VALUE

  return (
    <Select value={value} onValueChange={onSelect} disabled={disabled}>
      <SelectTrigger
        size="sm"
        className={className ?? "max-w-56"}
        aria-label={label}
        title={label}
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={DEFAULT_MODEL_VALUE}>默认模型</SelectItem>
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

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
 *
 * ## 外观（重构后）
 *
 * 触发器的样子**不在这里定义** —— 新版 `SelectTrigger` 本身就是一颗
 * `field` 药丸（`rounded-full border-transparent bg-foreground/[0.04]`，
 * 聚焦 `ring-2 ring-foreground/15`），和输入框、下拉菜单同一套表面语言。
 * 这里只补三件它不知道该知道的事：
 *
 * - 高度按 `default`（32px）走：对话页里它要和发送键、⋯ 菜单齐平，
 *   问答页里它和输入框并排，32px 那个档两边都对；
 * - 字号收一档到 `12.5px`：它读起来是「当前设置」，不是表单标签；
 * - 宽度上限收在 `max-w-56`：长模型名（`claude-3-5-sonnet-latest`）要能
 *   整条读出来，但不能把工具栏挤变形。
 *
 * 调用方传进来的 `className` 仍然只用来**加**东西（问答页传 `w-44`），
 * 不会被这里的默认值顶掉 —— 两处共用一个组件的前提是它俩都能只调宽窄。
 *
 * ## `chip` 档（2026-11 布局落版）
 *
 * 对话页那个位置要的是 demo 的 `.model-chip`：**没有填充底色**的一小截
 * 文字 + 一个状态点 + 一个细 chevron，看起来是输入框的一部分，而不是嵌进去
 * 的一个表单控件。所以这里加一个显式的 `chip` 开关，而不是改默认值 ——
 * 默认值同时被问答页的参数栏用着（`ask-section.tsx` 传 `w-44`），把默认改成
 * 透明会让那边的工具栏出现一个"看不出边界"的控件，那是我没理由顺手改的地方。
 *
 * 高度走 `SelectTrigger` 自己的 `size="sm"`（`data-[size=sm]:h-7`）而不是
 * 在 className 里写 `h-7`：`data-[size=default]:h-8` 的选择器权重比裸
 * `.h-7` 高，写 className 是压不掉它的。
 *
 * 那个**状态点**（`size-2 rounded-full`）是 demo 里 `.model-chip` 开头的蓝点：
 * 它表示"这个模型现在可用"。取不到清单时变红 —— 一个永远蓝的点等于没信息。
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
  /**
   * 窄版观感（demo 的 `.model-chip`）：无填充底、`h-7`、12px、前置状态点。
   * 对话页用；问答页的参数栏不用（那里需要看得见的控件边界）。
   */
  chip?: boolean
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

  // 状态点的颜色只有两档：能选（蓝）/ 取不到清单（红）。
  // 加载中不单独配色 —— 那时触发器整体是 `disabled:opacity-50`，
  // 再叠一层黄/灰只会让人以为"模型出问题了"。
  const dotClass =
    catalog.phase === "error"
      ? "bg-red-600 dark:bg-red-400"
      : "bg-blue-500 dark:bg-blue-400"

  return (
    <Select value={value} onValueChange={onSelect} disabled={disabled}>
      <SelectTrigger
        size={chip ? "sm" : "default"}
        className={cn(
          // 只补 SelectTrigger 不知道的事：宽度上限、字号、窄一点的 chevron
          // （默认 size-4 在 12.5px 的文字旁边偏大）。
          "max-w-56 gap-1.5 text-[12.5px] [&_svg]:size-3",
          // chip 档：把药丸的填充底去掉，改成"悬停才浮出来"的一小截文字。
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

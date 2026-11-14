/**
 * 检索与问答共用的参数栏：Top-K / 模式 / 精排。
 *
 * 抽成一个组件的原因不是省代码，是**保证两个区块的语义一致**：
 * 检索的 top_k 和问答的 top_k 是同一个后端参数，两处渲染成不同的默认值
 * 或不同的模式顺序，用户会以为它们是两个不同的东西。
 *
 * 生成模型用 `modelSlot`（ReactNode）而不是在这里自己渲染选择器：检索页
 * 根本没有生成段，让这个组件知道「模型目录」「对话页的选择」那些概念，
 * 只会让它依赖一堆与参数栏无关的状态。问答页传一个 `ModelPicker` 进来即可。
 *
 * ## 2026-11-15：从「三组标签 + 控件」改成「一排药丸」
 *
 * 原来是 `flex flex-wrap items-end gap-3` 里塞三块 `flex-col gap-1.5`，
 * 每块上面一个 11px 标签、下面一个控件，读起来像一张小表单，占三行高。
 * 设计稿里同一行信息的表达是**药丸**：`top-k 5`、`混合`、`精排 开`。
 *
 * 换掉的理由不只是好看：
 * - 标签与控件上下分家时，视线要在两行之间来回配对（改 top-k 得先抬头
 *   找「返回条数」在哪）；药丸把标签和值框进同一个圆角，配对是免费的。
 * - 参数栏在检索页要和输入框、提交键挤在同一行（`size="md"`），在问答页
 *   要当 composer 的工具行（默认 `sm`）。药丸这两种高度都撑得住，
 *   「标签在上」的排版做不到 —— 它一压扁就糊成一团。
 *
 * 标签没有删掉，改成 `sr-only`：视觉上离开，无障碍树里还在，`htmlFor`
 * 与 `id` 的配对完全保留（`rag-topk` / `rag-mode` / `rag-rerank` / `rag-model`）。
 */

import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import type { SearchMode } from "@/lib/api"
import { clampTopK, TOP_K_MAX, TOP_K_MIN } from "@/features/rag/use-rag"
import type { RagParams } from "@/features/rag/use-rag"
import { cn } from "cn"

const MODE_OPTIONS: Array<{ value: SearchMode; label: string }> = [
  { value: "hybrid", label: "混合" },
  { value: "vector", label: "纯向量" },
  { value: "bm25", label: "纯关键词" },
]

/** 药丸底色：与 `pill-tool` 同一配方（前景色 4% 叠在页面上）。 */
const pillBase =
  "inline-flex shrink-0 items-center gap-1.5 rounded-full bg-foreground/[0.04] px-2.5 text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.06] motion-reduce:transition-none dark:bg-foreground/[0.06] dark:hover:bg-foreground/[0.09]"

/** 药丸里的值：比标签亮一点，值才是要读的东西。 */
const valueClass = "font-mono text-[11px] tabular-nums text-foreground/70"

export function RagParamsBar({
  value,
  onChange,
  disabled,
  modelSlot,
  className,
  size = "sm",
}: {
  value: RagParams
  onChange: (next: RagParams) => void
  disabled?: boolean
  /** 生成模型选择器；只有问答页会传（检索页没有生成段）。 */
  modelSlot?: React.ReactNode
  className?: string
  /**
   * 药丸高度。
   * - `sm`（默认）：`h-7` —— 问答页 composer 的工具行，要和发送键同高；
   * - `md`：`h-10` —— 检索页那一行，要和查询输入框同高。
   *
   * 传的是高度而不是「场景名」：这个组件不该知道自己是躺在哪一页。
   */
  size?: "sm" | "md"
}) {
  const pillClass = cn(pillBase, size === "md" ? "h-10" : "h-7")

  return (
    // 不带边框和底色：这一行是参数区，不是又一张卡片。
    // 早先是 `rounded-lg border bg-muted/40 p-3`，视觉上是"卡中卡"。
    <div
      className={cn(
        // 药丸之间 gap-1：它们是一个词组，词间用空格不用换行。
        "flex flex-wrap items-center gap-1",
        size === "md" ? "text-[12px]" : "text-[11px]",
        className
      )}
    >
      <div className={pillClass}>
        <Label htmlFor="rag-topk" className="sr-only">
          返回条数
        </Label>
        {/* 等宽小字 `top-k` 是这一项的"单位"，值紧挨着它读作 `top-k 5`。 */}
        <span aria-hidden className="font-mono text-[11px] text-muted-foreground/70">
          top-k
        </span>
        <Input
          id="rag-topk"
          type="number"
          min={TOP_K_MIN}
          max={TOP_K_MAX}
          value={value.topK}
          onChange={(event) =>
            onChange({ ...value, topK: clampTopK(event.target.valueAsNumber) })
          }
          disabled={disabled}
          // 数字框在药丸里必须变成"一段可编辑的文字"：去掉自己的底、边、
          // 圆角、内边距和聚焦环，只剩数字；再藏掉上下箭头，否则药丸会被
          // 撑高、而且箭头和药丸的圆角打架。
          className="h-5 w-6 rounded-none border-0 bg-transparent px-0 text-center font-mono text-[11px] tabular-nums shadow-none [appearance:textfield] hover:bg-transparent focus-visible:bg-transparent focus-visible:ring-0 [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none md:text-[11px] dark:bg-transparent dark:hover:bg-transparent dark:focus-visible:bg-transparent"
        />
      </div>

      <div className={pillClass}>
        <Label htmlFor="rag-mode" className="sr-only">
          模式
        </Label>
        <Select
          value={value.mode}
          onValueChange={(next) => onChange({ ...value, mode: next as SearchMode })}
          disabled={disabled}
        >
          {/* 触发器脱掉自己的底与边框，只留文字 + 一个 12px 的箭头。
              `data-[size=sm]:h-5` 是为了压掉 size 变体自带的 `h-7`——
              twMerge 认变体前缀，同变体同属性后来的赢。 */}
          <SelectTrigger
            id="rag-mode"
            size="sm"
            className="h-5 w-auto gap-1 rounded-none border-0 bg-transparent px-0 py-0 font-normal text-[11px] text-foreground/70 shadow-none data-[size=sm]:h-5 hover:bg-transparent focus-visible:ring-0 dark:bg-transparent dark:hover:bg-transparent [&_svg]:size-3 [&_svg]:opacity-60"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {MODE_OPTIONS.map((option) => (
              <SelectItem key={option.value} value={option.value}>
                {option.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      <div className={pillClass}>
        <Label htmlFor="rag-rerank" className="sr-only">
          精排
        </Label>
        {/* 精排是开关，不显示成 `精排 开` 两个互不相干的词：开关本身
            就是值，文字只是把开关的状态念出来（`aria-hidden`，屏幕阅读器
            从 Switch 的 role 直接读到 checked）。 */}
        <Switch
          id="rag-rerank"
          size="sm"
          checked={value.rerank}
          onCheckedChange={(checked) => onChange({ ...value, rerank: checked })}
          disabled={disabled}
        />
        <span aria-hidden className="font-mono text-[11px]">
          <span className="text-muted-foreground/70">精排</span>{" "}
          <span className={valueClass}>{value.rerank ? "开" : "关"}</span>
        </span>
      </div>

      {modelSlot ? (
        <div className={pillClass}>
          <Label htmlFor="rag-model" className="sr-only">
            回答模型
          </Label>
          {/* 选择器自带样子（`ModelPicker` 内部就是个 Select 触发器），
              这里只接管它在药丸里的高度。 */}
          <div className="flex h-5 items-center">{modelSlot}</div>
        </div>
      ) : null}
    </div>
  )
}

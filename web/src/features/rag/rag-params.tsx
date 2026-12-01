/** 检索与问答共用的参数栏（Top-K / 模式 / 精排，两页共用同一份后端参数避免默认值分歧）；生成模型通过 `modelSlot` 注入，检索页不传。 */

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

const pillBase =
  "inline-flex shrink-0 items-center gap-1.5 rounded-full bg-foreground/[0.04] px-2.5 text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.06] motion-reduce:transition-none dark:bg-foreground/[0.06] dark:hover:bg-foreground/[0.09]"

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
 * 药丸高度：`sm` = h-7（问答 composer 工具行），`md` = h-10（检索页输入框同高）。
 */
  size?: "sm" | "md"
}) {
  const pillClass = cn(pillBase, size === "md" ? "h-10" : "h-7")

  return (
    <div
      className={cn(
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
          // 数字框剥成一段可编辑文字：去掉底/边/内边距/聚焦环并藏掉上下箭头，否则撑高药丸。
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

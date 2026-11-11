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

export function RagParamsBar({
  value,
  onChange,
  disabled,
  modelSlot,
  className,
}: {
  value: RagParams
  onChange: (next: RagParams) => void
  disabled?: boolean
  /** 生成模型选择器；只有问答页会传（检索页没有生成段）。 */
  modelSlot?: React.ReactNode
  className?: string
}) {
  return (
    // 不带边框和底色：这一行是面板里的参数区，不是又一张卡片。
    // 早先是 `rounded-lg border bg-muted/40 p-3`，视觉上是"卡中卡"。
    <div className={cn("flex flex-wrap items-end gap-3", className)}>
      <div className="flex flex-col gap-1">
        <Label htmlFor="rag-topk" className="text-muted-foreground text-xs">
          返回条数
        </Label>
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
          className="w-20 tabular-nums"
        />
      </div>

      <div className="flex flex-col gap-1">
        <Label htmlFor="rag-mode" className="text-muted-foreground text-xs">
          模式
        </Label>
        <Select
          value={value.mode}
          onValueChange={(next) => onChange({ ...value, mode: next as SearchMode })}
          disabled={disabled}
        >
          <SelectTrigger id="rag-mode" size="default" className="w-40">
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

      <div className="flex flex-col gap-1">
        <Label htmlFor="rag-rerank" className="text-muted-foreground text-xs">
          精排
        </Label>
        <div className="flex h-8 items-center gap-2">
          <Switch
            id="rag-rerank"
            checked={value.rerank}
            onCheckedChange={(checked) => onChange({ ...value, rerank: checked })}
            disabled={disabled}
          />
          <span className="text-xs">{value.rerank ? "开" : "关"}</span>
        </div>
      </div>

      {modelSlot ? (
        <div className="flex flex-col gap-1">
          <Label htmlFor="rag-model" className="text-muted-foreground text-xs">
            回答模型
          </Label>
          <div className="flex h-8 items-center">{modelSlot}</div>
        </div>
      ) : null}
    </div>
  )
}

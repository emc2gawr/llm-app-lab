/**
 * 检索命中的公共小构件：kind 徽标、匹配来源徽标、相似度条。
 *
 * 单独一个文件是因为命中和引用两处都要用 kind / 相似度，
 * 各写一遍必然出现"列表里是 92%、引用卡里是 0.92"这种不一致。
 */

import { BracesIcon, FileTextIcon, ListChecksIcon } from "lucide-react"

import { Badge } from "@/components/ui/badge"
import { Progress } from "@/components/ui/progress"
import { distanceToSimilarity, formatPct, toProgressValue } from "@/lib/format"
import type { SearchHit } from "@/lib/api"
import { cn } from "cn"

/**
 * 切片类型徽标。
 *
 * 用「文字 + 图标」而不是颜色区分：这套主题是纯 neutral，
 * 没有 success/warning 语义色，靠颜色单打独斗在深色模式下会失效。
 */
export function KindBadge({ kind }: { kind: SearchHit["kind"] }) {
  if (kind === "table") {
    return (
      <Badge variant="secondary" className="gap-1">
        <BracesIcon />
        表格
      </Badge>
    )
  }
  if (kind === "notes") {
    return (
      <Badge variant="outline" className="gap-1">
        <ListChecksIcon />
        备注
      </Badge>
    )
  }
  return (
    <Badge variant="outline" className="gap-1">
      <FileTextIcon />
      正文
    </Badge>
  )
}

/**
 * 命中来自哪一路。
 *
 * 混合检索的可解释性全靠这一行：`both` 说明两路都捞到了（最可信），
 * 只有 `vector` 或只有 `bm25` 说明是单路贡献的。
 */
export function MatchedByBadge({ matchedBy }: { matchedBy: SearchHit["matched_by"] }) {
  const label =
    matchedBy === "both" ? "双路" : matchedBy === "vector" ? "向量" : "关键词"
  return (
    <Badge variant={matchedBy === "both" ? "secondary" : "outline"}>{label}</Badge>
  )
}

/**
 * 相似度条。
 *
 * **必须传 `distance`，不能传 `score`**：`score` 在 vector（1−distance）、
 * bm25（原始分）、hybrid（RRF 分）之间量纲不同，做成进度条会让三个模式
 * 互相矛盾。bm25 命中没有 `distance`，此时不画条。
 *
 * ## 为什么保留 `Progress` 而不是自己写 track + fill
 *
 * 设计稿里是 `<div class="h-1 w-8 …"><div style="width:91%"></div></div>`，
 * 手写一遍要自己处理圆角、深色模式的底色、宽度夹取。`ui/progress` 已经是
 * 同一套配方（`h-1` 轨道 `bg-foreground/[0.06]`、指示条 `bg-foreground`、
 * 两端 `rounded-full`），只是用 `translateX` 而不是 `width` 表达进度 ——
 * 视觉结果一致，还多带了 `aria-label` 与阈值夹取。宽度按设计稿给
 * `w-8 sm:w-12`：条子固定宽、和百分比同一行，比 `flex-1` 撑满整页好读。
 */
export function SimilarityBar({
  distance,
  className,
}: {
  distance: number | null
  className?: string
}) {
  const similarity = distanceToSimilarity(distance)

  if (similarity === null) {
    return (
      <span
        className={cn(
          "truncate text-[11px] text-muted-foreground",
          className
        )}
      >
        无相似度
      </span>
    )
  }

  return (
    <span className={cn("inline-flex min-w-0 items-center gap-1.5", className)}>
      <Progress
        value={toProgressValue(similarity)}
        // 轨道宽度与右侧百分比的固定宽度是配对的：两者合计 14/20，
        // 五个结果对齐在同一列，才看得出谁更靠前。
        className="w-8 shrink-0 sm:w-12"
        aria-label={`相似度 ${formatPct(similarity)}`}
      />
      <span className="w-6 shrink-0 text-right font-mono text-[11px] tabular-nums text-muted-foreground sm:w-7">
        {formatPct(similarity)}
      </span>
    </span>
  )
}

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
 * 条子固定 48px 宽、和百分比同行内联：早先让它 `flex-1` 撑满，
 * 结果 1500px 宽屏上一条进度条横跨整页，百分比飘到屏幕最右边，
 * 眼睛根本连不起来。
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
      <span className={cn("text-muted-foreground text-xs", className)}>
        无相似度
      </span>
    )
  }

  return (
    <span className={cn("inline-flex items-center gap-1.5", className)}>
      <Progress
        value={toProgressValue(similarity)}
        className="w-12"
        aria-label={`相似度 ${formatPct(similarity)}`}
      />
      <span className="text-xs tabular-nums">{formatPct(similarity)}</span>
    </span>
  )
}

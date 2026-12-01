/** 检索命中的公共小构件：kind 徽标、匹配来源徽标、相似度条。 */

import { BracesIcon, FileTextIcon, ListChecksIcon } from "lucide-react"

import { Badge } from "@/components/ui/badge"
import { Progress } from "@/components/ui/progress"
import { distanceToSimilarity, formatPct, toProgressValue } from "@/lib/format"
import type { SearchHit } from "@/lib/api"
import { cn } from "cn"

/** 切片类型徽标：用「文字 + 图标」而不是颜色（主题是纯 neutral）。 */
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

/** 命中来自哪一路：`both` 最可信，单路说明只有那一路贡献。 */
export function MatchedByBadge({ matchedBy }: { matchedBy: SearchHit["matched_by"] }) {
  const label =
    matchedBy === "both" ? "双路" : matchedBy === "vector" ? "向量" : "关键词"
  return (
    <Badge variant={matchedBy === "both" ? "secondary" : "outline"}>{label}</Badge>
  )
}

/** 相似度条：必须传 `distance`，不能传 `score`（score 在 vector/bm25/hybrid 间量纲不同）；bm25 命中没有 distance，此时不画条。 */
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
        className="w-8 shrink-0 sm:w-12"
        aria-label={`相似度 ${formatPct(similarity)}`}
      />
      <span className="w-6 shrink-0 text-right font-mono text-[11px] tabular-nums text-muted-foreground sm:w-7">
        {formatPct(similarity)}
      </span>
    </span>
  )
}

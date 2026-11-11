/**
 * ② 检索结果卡片 + 检索参数栏。
 *
 * 一张卡片要回答四个问题（交接文档 §8.5）：
 * 1. 这块内容是**哪份文档的哪一页**（`filename` / `page` / `section`）；
 * 2. 它是**什么类型**的切片（`kind`：正文 / 表格 / 备注）；
 * 3. 它**有多像**（`distance` → 相似度条；**不用 `score`**，见下面的注释）；
 * 4. 它**是怎么被捞回来的**（`matched_by` + `vector_rank` / `lexical_rank` + `rerank_score`）。
 */

import { ChevronDownIcon, QuoteIcon } from "lucide-react"

import { KindBadge, MatchedByBadge, SimilarityBar } from "@/features/rag/rag-badges"
import { modeLabel } from "@/features/rag/rag-labels"
import { Badge } from "@/components/ui/badge"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import type { SearchHit, SearchResponse } from "@/lib/api"
import { formatInt, formatMs } from "@/lib/format"

/** 折叠状态下展示的正文长度。够看出相关性，又不至于把卡片撑成一屏。 */
const PREVIEW_CHARS = 180

export function SearchMeta({ data }: { data: SearchResponse }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs">
      <Badge variant="outline">{modeLabel(data.mode)}</Badge>
      <Badge variant="outline" className="tabular-nums">
        {formatInt(data.hits.length)} / {formatInt(data.top_k)} 条
      </Badge>
      <Badge variant="outline" className="tabular-nums">
        {formatMs(data.took_ms)}
      </Badge>
      {/*
        `model` 为 null 的唯一情况是 mode=bm25：那次请求根本没有向量化。
        显示一个模型名是在说谎，所以这里显式说「未向量化」。
        这个值来自 embedder 对象而不是配置 —— `EMBEDDING_PROVIDER=local` 时
        真正干活的是 local_embedding_model，照配置回显会长期显示一个从没被
        调用过的名字。
      */}
      <span className="text-muted-foreground">
        {data.model === null
          ? "未向量化（纯关键词）"
          : `索引 ${data.provider} / ${data.model} · ${formatInt(data.dim)} 维`}
      </span>
    </div>
  )
}

/**
 * 精排元信息。
 *
 * 这块是"精排 +15.3pp 换 21 倍延迟"这个取舍的取证材料：
 * 关掉精排时 `rerank` 为 null，开着但没生效时 `applied=false` + `reason`，
 * 真正生效时才有 `candidates` / `took_ms` / `tokens` / `overlap` 四个数。
 */
export function RerankNote({ rerank }: { rerank: SearchResponse["rerank"] }) {
  if (!rerank) {
    return null
  }

  if (!rerank.applied) {
    // 原始 reason 是给排障用的（"本地重排没有返回 logprobs"），
    // 界面上只留一句结论，详细信息挂在 title 里。
    return (
      <p className="text-muted-foreground text-xs" title={rerank.reason ?? undefined}>
        精排未生效，已按粗排顺序返回
      </p>
    )
  }

  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs">
      <Badge variant="secondary">精排已生效</Badge>
      {/*
        模型名来自重排客户端对象（`RerankOutcome.model`），不是配置：
        `RERANK_PROVIDER=local` 时真正被调用的是 local_rerank_model，
        照配置显示会长期显示一个从没被调用过的名字。
      */}
      {rerank.model ? (
        <span className="font-mono text-muted-foreground">{rerank.model}</span>
      ) : null}
      <span className="text-muted-foreground tabular-nums">
        候选 {formatInt(rerank.candidates)} 条 · {formatMs(rerank.took_ms)}
      </span>
    </div>
  )
}

export function HitCard({ hit, rank }: { hit: SearchHit; rank: number }) {
  const collapsible = hit.content.length > PREVIEW_CHARS

  return (
    // 不加边框、不加圆角：这张卡本身已经在 FramePanel 里了，
    // 再套一层圆角边框就是卡中卡。列表用分隔线区分，跟真实控制台的
    // 命中列表密度一致（LiteLLM 的请求表也是这种一条一条的排法）。
    <div className="flex flex-col gap-1.5 py-3">
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge variant="outline" className="tabular-nums">
          #{formatInt(rank)}
        </Badge>
        <KindBadge kind={hit.kind} />
        <MatchedByBadge matchedBy={hit.matched_by} />
        <span
          className="min-w-0 truncate font-medium text-xs"
          title={hit.filename}
        >
          {hit.filename}
        </span>
        <span className="shrink-0 text-muted-foreground text-xs tabular-nums">
          p{formatInt(hit.page)}
        </span>
        {hit.section ? (
          <span
            className="min-w-0 truncate text-muted-foreground text-xs"
            title={hit.section}
          >
            · {hit.section}
          </span>
        ) : null}
        <SimilarityBar distance={hit.distance} className="ml-auto shrink-0" />
      </div>

      <Collapsible>
        {/* 只给两行：切片原文里带 PDF 的硬换行，原样铺开会把每条拉成七八行，
            一屏只能看两条。展开后才看全文。 */}
        <p className="line-clamp-2 text-muted-foreground text-xs leading-relaxed">
          {collapseWhitespace(hit.content)}
        </p>
        <CollapsibleContent className="flex flex-col gap-1.5">
          <p className="whitespace-pre-wrap break-words text-muted-foreground text-xs leading-relaxed">
            {hit.content}
          </p>
          <dl className="flex flex-wrap gap-x-3 gap-y-1 text-muted-foreground text-xs">
            <Metric label="距离" value={num(hit.distance)} />
            <Metric label="分数" value={num(hit.score)} />
            <Metric label="向量名次" value={formatRank(hit.vector_rank)} />
            <Metric label="关键词名次" value={formatRank(hit.lexical_rank)} />
            <Metric label="精排分" value={num(hit.rerank_score)} />
          </dl>
        </CollapsibleContent>
        {collapsible ? (
          <CollapsibleTrigger className="mt-1 inline-flex items-center gap-1 text-muted-foreground text-xs transition-colors hover:text-foreground">
            <ChevronDownIcon className="size-3" />
            展开
          </CollapsibleTrigger>
        ) : null}
      </Collapsible>
    </div>
  )
}

/** PDF 抽出来的文本带硬换行，压成单行才适合做两行截断的预览。 */
function collapseWhitespace(text: string): string {
  return text.replace(/\s+/g, " ").trim()
}

export function HitList({ hits }: { hits: SearchHit[] }) {
  return (
    <div className="flex flex-col divide-y">
      {hits.map((hit, index) => (
        <HitCard key={hit.chunk_id} hit={hit} rank={index + 1} />
      ))}
    </div>
  )
}

/** `score` 只在同一模式内可比，所以这里只给原始数值，不画条也不做归一。 */
function num(value: number | null): string {
  if (value === null || !Number.isFinite(value)) {
    return "—"
  }
  return value.toFixed(4)
}

/**
 * 名次是整数，不能套 `num()`。
 * 用 `toFixed(4)` 会把它渲染成「1.0000」，读起来像一个小数分数，
 * 而它其实只是"这条在向量通道里排第 1"。
 */
function formatRank(value: number | null): string {
  if (value === null || !Number.isFinite(value)) {
    return "—"
  }
  return formatInt(value)
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline gap-1">
      <dt>{label}</dt>
      <dd className="tabular-nums">{value}</dd>
    </div>
  )
}

/** 命中列表为空时的说明。区分"没搜到"和"还没搜"，两者文案不同。 */
export function HitsSummary({ hits }: { hits: SearchHit[] }) {
  const vectorOnly = hits.filter((hit) => hit.matched_by === "vector").length
  const lexicalOnly = hits.filter((hit) => hit.matched_by === "bm25").length
  const both = hits.filter((hit) => hit.matched_by === "both").length

  if (hits.length === 0) {
    return null
  }

  return (
    <div className="flex flex-wrap items-center gap-1.5 text-muted-foreground text-xs">
      <QuoteIcon className="size-3" />
      <span className="tabular-nums">
        双路 {formatInt(both)} · 仅向量 {formatInt(vectorOnly)} · 仅关键词{" "}
        {formatInt(lexicalOnly)}
      </span>
    </div>
  )
}

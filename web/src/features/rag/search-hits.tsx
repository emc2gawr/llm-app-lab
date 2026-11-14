/**
 * ② 检索结果：元信息条 + 平铺的命中行。
 *
 * 一行要回答四个问题：
 * 1. 这块内容是**哪份文档的哪一页**（`filename` / `page` / `section`）；
 * 2. 它是**什么类型**的切片（`kind`：正文 / 表格 / 备注）；
 * 3. 它**有多像**（`distance` → 相似度条；**不用 `score`**，见下面的注释）；
 * 4. 它**是怎么被捞回来的**（`matched_by` + `vector_rank` / `lexical_rank` + `rerank_score`）。
 *
 * ## 从「卡片」改成「行」
 *
 * 原来每条命中是一张带圆角、带悬停底色的卡片，上下还各留一段间距。问题不在
 * 单张好看不好看，在于**它把列表切碎了**：五条命中变成五个独立的块，眼睛得
 * 一次次重新找起点，而这里真正要比的是"这五条谁更靠前、相似度差多少"。
 *
 * 现在整份列表是一条连续的表：相邻两条之间一条 `divide-y` 细线，整组上下
 * 各一条 `border-y` 边界，序号用等宽数字贴在左边。扫读的路径变成一条竖线，
 * 相似度条全部对齐在右侧同一列 —— 这才是"比较"需要的形状。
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

/** 折叠状态下展示的正文长度。够看出相关性，又不至于把一行撑成一屏。 */
const PREVIEW_CHARS = 180

/** 序号 chip：设计稿里的 `bg-foreground/[0.06]` 方角块，等宽数字右对齐。 */
const rankChip =
  "mt-0.5 shrink-0 rounded-md bg-foreground/[0.06] px-1.5 py-0.5 font-mono text-[10.5px] tabular-nums text-muted-foreground"

/** 单行内的等宽元信息：文件名 / 页码 / 小节 / 通道。 */
const rowMeta = "font-mono text-[11px] text-muted-foreground"

export function SearchMeta({ data }: { data: SearchResponse }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <p className="font-mono text-[11px] tracking-tight text-muted-foreground uppercase">
        {formatInt(data.hits.length)} 条命中 · {formatMs(data.took_ms)}
      </p>
      <p className="font-mono text-[11px] text-muted-foreground/70">
        {modeLabel(data.mode)} · top-k {formatInt(data.top_k)}
        {/*
          `model` 为 null 的唯一情况是 mode=bm25：那次请求根本没有向量化。
          显示一个模型名是在说谎，所以这里显式说「未向量化」。
          这个值来自 embedder 对象而不是配置 —— `EMBEDDING_PROVIDER=local` 时
          真正干活的是 local_embedding_model，照配置回显会长期显示一个从没被
          调用过的名字。
        */}
        {data.model === null
          ? " · 未向量化"
          : ` · ${data.model} · ${formatInt(data.dim)} 维`}
      </p>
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
      <p
        className="text-[11px] text-muted-foreground leading-relaxed"
        title={rerank.reason ?? undefined}
      >
        精排未生效，已按粗排顺序返回
      </p>
    )
  }

  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-muted-foreground">
      <Badge variant="secondary">精排已生效</Badge>
      {/*
        模型名来自重排客户端对象（`RerankOutcome.model`），不是配置：
        `RERANK_PROVIDER=local` 时真正被调用的是 local_rerank_model，
        照配置显示会长期显示一个从没被调用过的名字。
      */}
      {rerank.model ? (
        <span className="font-mono">{rerank.model}</span>
      ) : null}
      <span className="tabular-nums">
        候选 {formatInt(rerank.candidates)} 条 · {formatMs(rerank.took_ms)}
      </span>
    </div>
  )
}

export function HitCard({ hit, rank }: { hit: SearchHit; rank: number }) {
  const collapsible = hit.content.length > PREVIEW_CHARS

  return (
    // 不加边框、不加圆角、不加间距：分隔线来自外层 `divide-y`，行只是
    // 一格一格的"记录"。`px-1` 让悬停底色比文字多出 4px，同时保持与
    // 上面元信息条的左边缘对齐。
    <div className="flex items-start gap-3 px-1 py-3 transition-colors duration-200 hover:bg-foreground/[0.03] motion-reduce:transition-none">
      <span className={rankChip}>{formatInt(rank)}</span>

      <div className="min-w-0 flex-1">
        {/* 只给两行：切片原文里带 PDF 的硬换行，原样铺开会把每条拉成七八行，
            一屏只能看两条。展开后才看全文。 */}
        <p className="line-clamp-2 text-[13px] leading-relaxed">
          {collapseWhitespace(hit.content)}
        </p>

        <div className="mt-1.5 flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1">
          <span
            className={`${rowMeta} min-w-0 truncate`}
            title={hit.filename}
          >
            {hit.filename}
          </span>
          <span className={`${rowMeta} shrink-0 tabular-nums`}>
            · 第 {formatInt(hit.page)} 页
          </span>
          {hit.section ? (
            <span
              className={`${rowMeta} min-w-0 truncate`}
              title={hit.section}
            >
              · {hit.section}
            </span>
          ) : null}
          <span className="shrink-0">
            <KindBadge kind={hit.kind} />
          </span>
          <span className="shrink-0">
            <MatchedByBadge matchedBy={hit.matched_by} />
          </span>
        </div>

        <Collapsible>
          <CollapsibleContent className="flex flex-col gap-2 pt-2">
            <p className="whitespace-pre-wrap break-words text-[13px] text-muted-foreground leading-relaxed">
              {hit.content}
            </p>
            <dl className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted-foreground">
              <Metric label="距离" value={num(hit.distance)} />
              <Metric label="分数" value={num(hit.score)} />
              <Metric label="向量名次" value={formatRank(hit.vector_rank)} />
              <Metric label="关键词名次" value={formatRank(hit.lexical_rank)} />
              <Metric label="精排分" value={num(hit.rerank_score)} />
            </dl>
          </CollapsibleContent>
          {collapsible ? (
            // 折叠开关做成一个无名的小药丸：它是"查看更多"而不是一个动作按钮，
            // 和周围的 13px 正文比，它必须明显更轻。
            <CollapsibleTrigger className="group/trigger mt-1 inline-flex w-fit items-center gap-1 rounded-full px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.04] hover:text-foreground motion-reduce:transition-none">
              <ChevronDownIcon className="size-3 transition-transform duration-200 group-aria-expanded/trigger:rotate-180 motion-reduce:transition-none" />
              展开
            </CollapsibleTrigger>
          ) : null}
        </Collapsible>
      </div>

      {/* 相似度固定在右侧同一列：五条都对齐，才比得出谁更靠前。
          `w-14 sm:w-20` 是给条子 + 百分比留的固定宽度，不参与 stream 布局。 */}
      <div className="flex w-14 shrink-0 items-center gap-1.5 sm:w-20 sm:gap-2">
        <SimilarityBar distance={hit.distance} />
      </div>
    </div>
  )
}

/** PDF 抽出来的文本带硬换行，压成单行才适合做两行截断的预览。 */
function collapseWhitespace(text: string): string {
  return text.replace(/\s+/g, " ").trim()
}

export function HitList({ hits }: { hits: SearchHit[] }) {
  return (
    // 整组上下各一条边界、中间一条条分隔线：这是一张表，不是一个卡片堆。
    <div className="flex flex-col divide-y divide-border/60 border-y border-border/60">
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
    <div className="flex flex-wrap items-center gap-1.5 font-mono text-[11px] text-muted-foreground">
      <QuoteIcon className="size-3 shrink-0" />
      <span className="tabular-nums">
        双路 {formatInt(both)} · 仅向量 {formatInt(vectorOnly)} · 仅关键词{" "}
        {formatInt(lexicalOnly)}
      </span>
    </div>
  )
}

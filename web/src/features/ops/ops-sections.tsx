/**
 * 运行状态页的数据区块。
 *
 * 布局来自已批准的 demo（`data-screen="ops"`）：页面是「左 KPI 竖轨 + 右内容列」。
 * 这个文件只负责右列里的三块内容，KPI 竖轨由 `ops-page.tsx` 直接摆 ——
 * 竖轨的数据跨区块（用量 + 熔断），放进任何单个区块里都会变成卡中卡。
 *
 * ## 为什么这些区块不再用 `Panel`
 *
 * `Panel` 的标题栏是自带 header 的（`px-4 pt-3.5`），而 demo 里右列每个区块
 * 是「标题 + 列表（`divide-y`）+ 可选的贴边脚注」三件套，列表要**贴着纸边**
 * 用分隔线，不想要 Panel 那层 `px-4 pb-4` 的内容内边距。所以这里用一个本地
 * `Block`：同一套纸配方（`paper`），标题与列表各自控内边距。
 *
 * 关键约束是**一层纸**：区块之内不再出现第二层带边框/带底色的容器，
 * 列表行之间只靠 `divide-y divide-border/60` 分隔。表单类的淡底
 * （`field`）只在「指标原文」的 `pre` 上出现，因为那是代码块，不是卡片。
 */

import { useState } from "react"
import {
  CheckIcon,
  ClockIcon,
  CopyIcon,
  HashIcon,
  ServerCrashIcon,
} from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import {
  formatInt,
  formatMs,
  formatUnixTime,
  formatUsd,
} from "@/lib/format"
import type { ResilienceSnapshot, UsageSnapshot } from "@/lib/api"
import { StateEmpty } from "@/components/state"
import { field, mono, paper } from "@/components/assistant-ui/elements/surfaces"
import { cn } from "cn"

// ---------------------------------------------------------------------------
// 共用配方
// ---------------------------------------------------------------------------

/** 一层纸。`paper` 配方（真源在 `assistant-ui/elements/surfaces`）加一个圆角，区块用它。 */
const block = cn(paper, "min-w-0 rounded-2xl")

/**
 * 区块外壳：标题（+ 右侧动作）在上，内容不带内边距 —— 由调用方决定是
 * 贴边的列表（`divide-y`）还是带 `px-4` 的内容块。
 *
 * `title` 用 13.5px 的区块标题，与 `ChartHeader`（ops-charts.tsx）同一层级，
 * 右列从上到下所有区块标题因此落在同一条视觉线上。
 */
function Block({
  title,
  actions,
  footer,
  children,
}: {
  title: string
  actions?: React.ReactNode
  footer?: React.ReactNode
  children: React.ReactNode
}) {
  return (
    <section className={block}>
      <header className="flex items-baseline justify-between gap-3 px-4 pt-3.5">
        <h2 className="text-[13.5px] font-medium tracking-tight">{title}</h2>
        {actions ? (
          <div className="flex shrink-0 items-center gap-1.5">{actions}</div>
        ) : null}
      </header>
      <div className="mt-2">{children}</div>
      {footer ? (
        <footer className="border-t border-border/60 px-4 py-2 font-mono text-[11px] text-muted-foreground">
          {footer}
        </footer>
      ) : null}
    </section>
  )
}

/**
 * 贴边列表：`divide-y` 画行间线，第一行上面再补一条 `border-t` 把列表与
 * 标题分开。行内边距固定 `px-4 py-2`，所以列表左右与标题对齐。
 */
const listShell = "divide-y divide-border/60 border-t border-border/60"
const rowBase = "flex items-center gap-2 px-4 py-2"

/** 列表里的小计数药丸：一层 6% 前景色，不画边框。 */
const countChip =
  "inline-flex h-5 shrink-0 items-center rounded-full bg-foreground/[0.06] px-2 text-[11px] leading-none font-medium tabular-nums text-muted-foreground"

/** 行右侧的元信息：等宽 + 等宽数字，纵向才对得齐。 */
const rowMeta = "ml-auto shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground"

// ---------------------------------------------------------------------------
// 用量账本
// ---------------------------------------------------------------------------

/**
 * 「用量与成本」区块。
 *
 * 四格大 KPI 已上移到页面级竖轨（那是整页的读数，不是这一块的），
 * 所以这里只留明细：按模型、最近请求。图由 `ops-charts.tsx` 的 `ChartsRow`
 * 摆在页面上，与这一块平级 —— 否则就变成"卡片里嵌两张卡片"。
 */
export function UsageSection({ usage }: { usage: UsageSnapshot }) {
  const models = Object.entries(usage.by_model)

  return (
    <Block
      title="用量与成本"
      actions={<span className={countChip}>{formatInt(usage.requests)} 次</span>}
      footer={`累计 ${formatInt(usage.total_tokens)} token · ${formatUsd(usage.cost_usd)} · 重启后归零`}
    >
      <ModelRows rows={models} />
      <RecentRows rows={usage.recent} />
    </Block>
  )
}

/**
 * 按模型的明细。
 *
 * 原来是 5 列的 `Table`；这里换成 `divide-y` 的键值行，原因有两个：
 * 一是在 `lg` 的右列里表格 5 列会挤到换行（`whitespace-nowrap` 下横向溢出），
 * 二是这一块的语义是"每个模型一行读数"，不是需要横向比对的数据表。
 * 主数值（次数 / tokens / 成本）放在右侧用等宽字对齐，纵向仍然能比。
 */
function ModelRows({
  rows,
}: {
  rows: Array<[string, UsageSnapshot["by_model"][string]]>
}) {
  if (rows.length === 0) {
    return <StateEmpty icon={<HashIcon />} title="还没有模型调用" />
  }

  return (
    <>
      {/* 子表头就是列图例：右侧这串等宽小字同时充当"这三列分别是什么"的说明，
          省掉一行专门解释。demo 的区块头也是这个套路（左标题 + 右 mono 元信息）。 */}
      <div className="flex items-baseline justify-between gap-3 px-4 pb-1">
        <span className="text-[11px] text-muted-foreground">按模型</span>
        <span className={cn(mono, "shrink-0 text-muted-foreground")}>
          次数 · 输入/输出 · 成本
        </span>
      </div>
      <div className={listShell}>
        {rows.map(([model, bucket]) => (
          <div key={model} className={rowBase}>
            <span className={cn(mono, "min-w-0 truncate text-foreground/80")}>
              {model}
            </span>
            <span className={rowMeta}>
              {formatInt(bucket.requests)} 次 · {formatInt(bucket.prompt_tokens)}/
              {formatInt(bucket.completion_tokens)} · {formatUsd(bucket.cost_usd)}
            </span>
          </div>
        ))}
      </div>
    </>
  )
}

/** 后端路由 → 用户看得懂的名字。原始路径放 title，排查时才看得到。 */
const ROUTE_LABELS: Record<string, string> = {
  "/v1/chat/completions": "对话",
  "/v1/extract": "抽取",
  "/v1/search": "检索",
  "/v1/ask": "问答",
  "/v1/documents": "上传",
}

function routeLabel(route: string) {
  return ROUTE_LABELS[route] ?? route
}

/**
 * 最近请求。
 *
 * 保留表格：这一块是真正需要横向比对的（token / 成本 / 延迟三列同时看），
 * 换成键值行会丢掉列对齐。宽屏下 `Table` 自带 `overflow-x-auto`，
 * 不会把右列撑破。
 */
function RecentRows({ rows }: { rows: UsageSnapshot["recent"] }) {
  if (rows.length === 0) {
    return <StateEmpty icon={<ClockIcon />} title="还没有请求" />
  }

  // 后端返回的是时间正序（最早在前），这里倒序，最新的排最上面。
  const ordered = [...rows].reverse()

  return (
    <div className="border-t border-border/60">
      <div className="px-4 pt-2.5 pb-1 text-[11px] text-muted-foreground">
        最近请求
      </div>
      <div className="px-2 pb-1">
        <Table className="text-[12.5px]">
          <TableHeader>
            <TableRow className="border-border/60 hover:bg-transparent">
              <TableHead className="h-7 font-normal">请求 ID</TableHead>
              <TableHead className="h-7 font-normal">路由</TableHead>
              <TableHead className="h-7 text-right font-normal">tokens</TableHead>
              <TableHead className="h-7 text-right font-normal">成本</TableHead>
              <TableHead className="h-7 text-right font-normal">延迟</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {ordered.map((row, index) => (
              // request_id 不是唯一键：/v1/extract 重试会给同一个 request_id 记两行，
              // 所以 key 必须带上位置，否则 React 会报 duplicate key。
              <TableRow key={`${row.request_id}-${index}`}>
                <TableCell
                  className={cn(mono, "py-1.5 text-foreground/80")}
                  title={row.model}
                >
                  {row.request_id}
                </TableCell>
                <TableCell className="py-1.5" title={row.route}>
                  {routeLabel(row.route)}
                </TableCell>
                <TableCell className="py-1.5 text-right tabular-nums">
                  {formatInt(row.total_tokens)}
                </TableCell>
                <TableCell className="py-1.5 text-right tabular-nums">
                  {formatUsd(row.cost_usd)}
                </TableCell>
                <TableCell className="py-1.5 text-right tabular-nums">
                  {formatMs(row.latency_ms)}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// 熔断与并发
// ---------------------------------------------------------------------------

/** 熔断器状态 → 视觉。颜色只标状态：正常绿、试探中蓝、熔断红。 */
const BREAKER_STATES: Record<string, { text: string; className: string }> = {
  closed: {
    text: "正常",
    className: "bg-emerald-500/[0.08] text-emerald-500",
  },
  half_open: {
    text: "试探中",
    className: "bg-blue-500/[0.08] text-blue-500 dark:text-blue-400",
  },
  open: {
    text: "已熔断",
    className: "bg-red-500/[0.06] text-red-600 dark:text-red-400",
  },
}

/** 列表行左侧的状态点：只描状态，不带文字（文字在右侧 meta 里）。 */
const BREAKER_DOTS: Record<string, string> = {
  closed: "bg-emerald-500",
  half_open: "bg-blue-500 dark:bg-blue-400",
  open: "bg-red-500",
}

function breakerBadge(state: string) {
  const known = BREAKER_STATES[state]
  return (
    <span
      title={state}
      className={cn(
        "inline-flex h-5 shrink-0 items-center rounded-full px-2 text-[11px] leading-none font-medium",
        known?.className ?? "bg-red-500/[0.06] text-red-600 dark:text-red-400"
      )}
    >
      {known?.text ?? state}
    </span>
  )
}

/**
 * 「熔断与并发」区块。
 *
 * demo 里这一块是三行「状态点 + 名字 + 右侧状态」，然后一条贴边的
 * mono 脚注写并发读数。并发在这里不重复四格 KPI（那属于页面竖轨），
 * 只用一行等宽文字 —— 它是排查时扫一眼的数字，不是重点读数。
 */
export function ResilienceSection({ data }: { data: ResilienceSnapshot }) {
  const breakers = Object.entries(data.circuit_breakers)
  const { concurrency, timeouts } = data

  return (
    <Block
      title="熔断与并发"
      actions={<span className={countChip}>{formatInt(breakers.length)} 个</span>}
      footer={`并发 ${concurrency.in_flight} / ${concurrency.max_concurrency} · 排队超时 ${concurrency.queue_timeout_s}s · 连接 ${timeouts.connect_s}s · 读取 ${timeouts.read_s}s`}
    >
      {breakers.length === 0 ? (
        <StateEmpty icon={<ServerCrashIcon />} title="还没有失败记录" />
      ) : (
        <div className={listShell}>
          {breakers.map(([key, value]) => (
            <div key={key} className={rowBase}>
              <span
                className={cn(
                  "size-1.5 shrink-0 rounded-full",
                  BREAKER_DOTS[value] ?? "bg-muted-foreground"
                )}
                aria-hidden="true"
              />
              <span className={cn(mono, "min-w-0 truncate text-foreground/80")}>
                {key}
              </span>
              <span className="ml-auto shrink-0">{breakerBadge(value)}</span>
            </div>
          ))}
        </div>
      )}
    </Block>
  )
}

// ---------------------------------------------------------------------------
// 指标原文
// ---------------------------------------------------------------------------

/**
 * 「运行指标」区块：Prometheus 原文。
 *
 * `pre` 是唯一保留淡底（`field`）的地方：它是一段代码，不是一张卡。
 * 圆角收到 `rounded-xl`（内嵌块那一档），与行内 `code` 的阶梯一致。
 */
export function MetricsSection({ text }: { text: string }) {
  const lineCount = text.trim() ? text.trim().split("\n").length : 0

  return (
    <Block
      title="运行指标"
      actions={
        <span className="font-mono text-[11px] text-muted-foreground">/metrics</span>
      }
    >
      {lineCount === 0 ? (
        <StateEmpty icon={<HashIcon />} title="没有指标" />
      ) : (
        <div className="px-4 pt-3 pb-4">
          <pre
            className={cn(
              field,
              "max-h-96 overflow-auto rounded-xl px-3.5 py-3 text-foreground/80",
              "font-mono text-[11px] leading-relaxed"
            )}
          >
            {text}
          </pre>
        </div>
      )}
    </Block>
  )
}

// ---------------------------------------------------------------------------
// 日志追踪
// ---------------------------------------------------------------------------

/**
 * 「日志追踪」区块。
 *
 * 保留原来的复制动作与 `useState`（行为不变），只换成 demo 的行形态：
 * 一行「最近一次 + 等宽 request_id + 复制按钮」，然后贴边脚注写更新时间。
 */
export function TraceSection({
  recent,
  fetchedAt,
}: {
  recent: UsageSnapshot["recent"]
  fetchedAt: number
}) {
  // 最近一条的 request_id 是最有用的排查起点。
  const latest = recent.length > 0 ? recent[recent.length - 1] : null
  const [copied, setCopied] = useState(false)

  const copyLatest = () => {
    if (latest === null) {
      return
    }
    void navigator.clipboard
      ?.writeText(latest.request_id)
      .then(() => {
        setCopied(true)
        window.setTimeout(() => {
          setCopied(false)
        }, 1500)
      })
      .catch(() => {
        // 剪贴板不可用（非安全上下文）时不提示，用户还能手动选中复制。
      })
  }

  return (
    <Block
      title="日志追踪"
      footer={`更新于 ${formatUnixTime(Math.floor(fetchedAt / 1000))}`}
    >
      {latest === null ? (
        <StateEmpty icon={<ClockIcon />} title="还没有记录" />
      ) : (
        <div className={listShell}>
          <div className={rowBase}>
            <span className="shrink-0 text-[11px] text-muted-foreground">
              最近一次
            </span>
            <code
              className={cn(
                field,
                mono,
                "min-w-0 truncate rounded-lg px-1.5 py-0.5 text-foreground/80"
              )}
              title={latest.request_id}
            >
              {latest.request_id}
            </code>
            <Button
              variant="ghost"
              size="xs"
              className="ml-auto shrink-0 text-muted-foreground"
              onClick={copyLatest}
            >
              {copied ? <CheckIcon /> : <CopyIcon />}
              {copied ? "已复制" : "复制"}
            </Button>
          </div>
        </div>
      )}
    </Block>
  )
}

/**
 * 运行状态页的数据区块：用量账本、熔断与并发、指标原文。
 *
 * 三个区块都只在 `state.phase === "ready"` 时渲染真实内容，
 * 各自在区域内处理空态 —— 没有一个整页 spinner。
 */

import { useState } from "react"
import {
  BracesIcon,
  CheckIcon,
  ClockIcon,
  CoinsIcon,
  CopyIcon,
  HashIcon,
  ServerCrashIcon,
  TimerIcon,
  ZapIcon,
} from "lucide-react"

import { KpiTile } from "@/components/kpi-tile"
import { Panel, PanelBody } from "@/components/panel"
import { CostChart, LatencyChart } from "@/features/ops/ops-charts"
import { Badge } from "@/components/ui/badge"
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
import { cn } from "cn"

// ---------------------------------------------------------------------------
// 用量账本
// ---------------------------------------------------------------------------

export function UsageSection({ usage }: { usage: UsageSnapshot }) {
  const models = Object.entries(usage.by_model)

  return (
    <Panel
      title="用量与成本"
      actions={
        <Badge variant="outline" className="tabular-nums">
          {formatInt(usage.requests)} 次
        </Badge>
      }
      footer={
        <p className="text-muted-foreground text-xs">
          重启后归零
        </p>
      }
    >
      <PanelBody>
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <KpiTile
            label="请求数"
            value={formatInt(usage.requests)}
            icon={<HashIcon className="size-3.5" />}
          />
          <KpiTile
            label="总 token"
            value={formatInt(usage.total_tokens)}
            icon={<ZapIcon className="size-3.5" />}
          />
          <KpiTile
            label="输入 / 输出 token"
            value={`${formatInt(usage.prompt_tokens)} / ${formatInt(usage.completion_tokens)}`}
            icon={<BracesIcon className="size-3.5" />}
          />
          <KpiTile
            label="累计成本"
            value={formatUsd(usage.cost_usd)}
            icon={<CoinsIcon className="size-3.5" />}
            hint={
              usage.cached_tokens > 0
                ? `含缓存命中 ${formatInt(usage.cached_tokens)} token`
                : undefined
            }
          />
        </div>

        <ModelTable rows={models} />
        {usage.recent.length > 0 ? (
          <div className="grid gap-4 lg:grid-cols-2">
            <CostChart recent={usage.recent} />
            <LatencyChart recent={usage.recent} />
          </div>
        ) : null}
        <RecentTable rows={usage.recent} />
      </PanelBody>
    </Panel>
  )
}

function ModelTable({
  rows,
}: {
  rows: Array<[string, UsageSnapshot["by_model"][string]]>
}) {
  if (rows.length === 0) {
    return (
      <StateEmpty
        icon={<BracesIcon />}
        title="还没有模型调用"
      />
    )
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="text-muted-foreground text-xs">按模型</div>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>模型</TableHead>
            <TableHead className="text-right">次数</TableHead>
            <TableHead className="text-right">输入</TableHead>
            <TableHead className="text-right">输出</TableHead>
            <TableHead className="text-right">成本</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map(([model, bucket]) => (
            <TableRow key={model}>
              <TableCell className="font-mono text-xs">{model}</TableCell>
              <TableCell className="text-right tabular-nums">
                {formatInt(bucket.requests)}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatInt(bucket.prompt_tokens)}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatInt(bucket.completion_tokens)}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatUsd(bucket.cost_usd)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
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

function RecentTable({ rows }: { rows: UsageSnapshot["recent"] }) {
  if (rows.length === 0) {
    return (
      <StateEmpty
        icon={<ClockIcon />}
        title="还没有请求"
      />
    )
  }

  // 后端返回的是时间正序（最早在前），这里倒序，最新的排最上面。
  const ordered = [...rows].reverse()

  return (
    <div className="flex flex-col gap-2">
      <div className="text-muted-foreground text-xs">最近请求</div>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>请求 ID</TableHead>
            <TableHead>路由</TableHead>
            <TableHead>模型</TableHead>
            <TableHead className="text-right">tokens</TableHead>
            <TableHead className="text-right">成本</TableHead>
            <TableHead className="text-right">延迟</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {ordered.map((row, index) => (
            // request_id 不是唯一键：/v1/extract 重试会给同一个 request_id 记两行，
            // 所以 key 必须带上位置，否则 React 会报 duplicate key。
            <TableRow key={`${row.request_id}-${index}`}>
              <TableCell className="font-mono text-xs">{row.request_id}</TableCell>
              <TableCell className="text-xs" title={row.route}>
                {routeLabel(row.route)}
              </TableCell>
              <TableCell className="font-mono text-xs">{row.model}</TableCell>
              <TableCell className="text-right tabular-nums">
                {formatInt(row.total_tokens)}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatUsd(row.cost_usd)}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {formatMs(row.latency_ms)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  )
}

// ---------------------------------------------------------------------------
// 熔断与并发
// ---------------------------------------------------------------------------

/** 熔断器状态 → 视觉。纯 neutral 主题没有 success/warning 色，
    所以用文案 + 徽标变体区分，不靠颜色单打独斗。 */
const BREAKER_LABELS: Record<string, { text: string; variant: "outline" | "secondary" | "destructive" }> = {
  closed: { text: "正常", variant: "outline" },
  half_open: { text: "试探中", variant: "secondary" },
  open: { text: "已熔断", variant: "destructive" },
}

function breakerBadge(state: string) {
  const known = BREAKER_LABELS[state]
  const text = known?.text ?? state
  return (
    <Badge variant={known?.variant ?? "destructive"} title={state}>
      {text}
    </Badge>
  )
}

export function ResilienceSection({
  data,
}: {
  data: ResilienceSnapshot
}) {
  const breakers = Object.entries(data.circuit_breakers)

  return (
    <Panel
      title="熔断与并发"
      footer={
        <p className="text-muted-foreground text-xs">
          连续 3 次失败后熔断，30 秒自动恢复
        </p>
      }
    >
      <PanelBody>
        <div className="flex flex-col gap-2">
          <div className="text-muted-foreground text-xs">熔断器</div>
          {breakers.length === 0 ? (
            <StateEmpty
              icon={<ServerCrashIcon />}
              title="还没有失败记录"
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>服务</TableHead>
                  <TableHead>状态</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {breakers.map(([key, value]) => (
                  <TableRow key={key}>
                    <TableCell className="font-mono text-xs">{key}</TableCell>
                    <TableCell>{breakerBadge(value)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </div>

        <ConcurrencyBlock data={data} />
      </PanelBody>
    </Panel>
  )
}

function ConcurrencyBlock({ data }: { data: ResilienceSnapshot }) {
  const { concurrency, timeouts } = data
  // 占用为 0 时也画一条 0% 的进度条，让"空"和"满"看起来是同一个控件。
  const used = Math.min(
    100,
    Math.max(
      0,
      concurrency.max_concurrency > 0
        ? (concurrency.in_flight / concurrency.max_concurrency) * 100
        : 0
    )
  )

  return (
    <div className="flex flex-col gap-3">
      <div className="text-muted-foreground text-xs">并发与超时</div>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <KpiTile
          label="占用 / 上限"
          value={`${concurrency.in_flight} / ${concurrency.max_concurrency}`}
          icon={<ZapIcon className="size-3.5" />}
          hint={`${used.toFixed(0)}% 占用`}
        />
        <KpiTile
          label="排队超时"
          value={concurrency.queue_timeout_s}
          unit="秒"
          icon={<TimerIcon className="size-3.5" />}
        />
        <KpiTile
          label="连接超时"
          value={timeouts.connect_s}
          unit="秒"
          icon={<ClockIcon className="size-3.5" />}
        />
        <KpiTile
          label="读取超时"
          value={timeouts.read_s}
          unit="秒"
          icon={<ClockIcon className="size-3.5" />}
        />
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// 指标原文
// ---------------------------------------------------------------------------

export function MetricsSection({ text }: { text: string }) {
  const lineCount = text.trim() ? text.trim().split("\n").length : 0

  return (
    <Panel
      title="运行指标"
      actions={
        <Badge variant="outline" className="tabular-nums">
          {formatInt(lineCount)} 行
        </Badge>
      }
    >
      {lineCount === 0 ? (
        <StateEmpty icon={<HashIcon />} title="没有指标" />
      ) : (
        <pre
          className={cn(
            "max-h-96 overflow-auto rounded-lg border bg-muted/40 p-3",
            "font-mono text-xs leading-relaxed"
          )}
        >
          {text}
        </pre>
      )}
    </Panel>
  )
}

// ---------------------------------------------------------------------------
// 日志追踪
// ---------------------------------------------------------------------------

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
    <Panel
      title="日志追踪"
      footer={
        <p className="text-muted-foreground text-xs">
          更新于 {formatUnixTime(Math.floor(fetchedAt / 1000))}
        </p>
      }
    >
      {latest === null ? (
        <StateEmpty icon={<ClockIcon />} title="还没有记录" />
      ) : (
        <PanelBody>
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="text-muted-foreground text-xs">最近一次</span>
            <code className="truncate rounded-md bg-muted px-1.5 py-0.5 font-mono text-xs">
              {latest.request_id}
            </code>
            <Button
              variant="ghost"
              size="xs"
              className="ml-auto"
              onClick={copyLatest}
            >
              {copied ? <CheckIcon /> : <CopyIcon />}
              {copied ? "已复制" : "复制"}
            </Button>
          </div>
        </PanelBody>
      )}
    </Panel>
  )
}

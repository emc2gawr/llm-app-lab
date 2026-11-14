/**
 * ③ 运行状态页。
 *
 * 布局：**顶部一排 KPI 读数带 + 下方整宽内容列**。
 *
 * ## 为什么 KPI 是页面级的一条带，而不是某区块里的四格
 *
 * 原来四格 KPI 是「用量与成本」这个 Panel 的第一行，于是它读起来像"用量区块的
 * 一部分"，而它其实是整页的读数：请求数/成本来自 usage，熔断器数量来自
 * resilience。提到页面级之后它同时覆盖两个数据源，也不再被某个区块的边框圈住。
 *
 * ## 为什么不是 demo 里的「左竖轨 + 右内容列」
 *
 * demo 那版落地后暴露一个问题：竖轨只有 5 项、总高约 355px，而右列内容有
 * 1200px 高 —— 竖轨下方**整整 850px 是空的**，视觉上像页面左边被挖掉一块
 * （用户原话：「运行状态左边留空太多了」）。竖轨适合"读数很多、每项都高"的
 * 仪表盘；这里只有 5 项、每项一行，横向排开更省空间也读得更快。
 *
 * ## 断点策略（这次最容易做错的地方）
 *
 * KPI 带在 `lg` 以下是**网格**：390px 时两列、`sm` 起三列、熔断器小屏独占一行
 * （`col-span-2`）。`lg` 起才切成一行五列 + 竖向分隔线
 * （`lg:flex lg:divide-x`）。窄屏若直接一行排开会把每项挤到只剩两个字符宽。
 *
 * ## 为什么页面自己写 padding，但不写滚动
 *
 * `web/src/App.tsx` 给所有页面套的是
 * `flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto` —— **只有滚动，没有
 * 内边距**（各页自己写 `mx-auto ... px-6`，列宽由页面决定）。所以这里再写
 * `overflow-y-auto` 会出现双滚动条，而 `px-6` 则必须自己补：漏了它内容会
 * 直接贴到视口边缘（实测 390px 下标题 left=0）。
 *
 * 列宽 `max-w-[76rem]`：这是全站最宽的一页（有折线图与六列表格），比知识库
 * 的 52rem 宽一档。早期是 58rem，KPI 从竖轨改成横排后需要更宽的行距。
 *
 * 垂直方向用 `pb-10` 收尾。
 */

import { RefreshCwIcon } from "lucide-react"

import { StateError } from "@/components/state"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import {
  MetricsSection,
  ResilienceSection,
  TraceSection,
  UsageSection,
} from "@/features/ops/ops-sections"
import { ChartsRow } from "@/features/ops/ops-charts"
import { useOpsData, type OpsData } from "@/features/ops/use-ops-data"
import { formatInt, formatMs, formatUsd } from "@/lib/format"
import { useAppState } from "@/lib/app-state"
import { cn } from "cn"

export function OpsPage() {
  const { state, refresh } = useOpsData()
  const { openSettings } = useAppState()

  return (
    <div className="mx-auto w-full max-w-[76rem] px-6 pb-10">
      {/* 页首行内布局：标题 + 一行说明在左，刷新在右。
          用 flex 而不是 PageHeader，因为 demo 里这行是 `items-end`：
          刷新按钮的底边与说明文字的底边对齐，而不是与整块文字居中。 */}
      <div className="flex items-end justify-between gap-4">
        <div className="min-w-0">
          <h1 className="font-medium text-[19px] tracking-tight">运行状态</h1>
          <p className="mt-1 text-[13px] text-muted-foreground">
            用量账本 / 熔断与并发 / 指标原文 / 日志追踪
          </p>
        </div>
        {/* ghost 按钮：整页只有一个动作，不做成实心主按钮抢注意力。 */}
        <Button
          variant="ghost"
          size="sm"
          className="shrink-0 text-muted-foreground"
          onClick={refresh}
          disabled={state.phase === "loading"}
        >
          <RefreshCwIcon />
          刷新
        </Button>
      </div>

      {state.phase === "loading" ? <OpsLoading /> : null}

      {state.phase === "error" ? (
        <div className="mt-6">
          <StateError
            error={state.error}
            onRetry={refresh}
            onOpenToken={() => {
              openSettings("token")
            }}
          />
        </div>
      ) : null}

      {state.phase === "ready" ? (
        <OpsReady data={state.data} fetchedAt={state.fetchedAt} />
      ) : null}
    </div>
  )
}

/**
 * 就绪态：**顶部一排 KPI + 下方整宽内容**。
 *
 * ## 为什么不再是「左竖轨 + 右内容列」
 *
 * demo 里那套是左竖轨，落地后暴露一个问题：竖轨只有 5 项、总高约 355px，
 * 而右列内容有 1200px 高 —— 竖轨下方**整整 850px 是空的**，视觉上像页面
 * 左边被挖掉一块（用户原话：「运行状态左边留空太多了」）。
 *
 * 竖轨这种形态适合"读数很多、每项都高"的仪表盘；这里只有 5 项、每项一行，
 * 横向排开反而更省空间也更像"整页的读数带"。所以改成顶部一排、整宽。
 *
 * `mt-6` 与页首说明之间留一档；KPI 带下面用 `border-b` 收边，替代原来的
 * 竖向分隔线。
 */
function OpsReady({ data, fetchedAt }: { data: OpsData; fetchedAt: number }) {
  return (
    <div className="mt-6 flex flex-col gap-5">
      <KpiStrip data={data} />

      {/* 内容列整宽：`min-w-0` 防止长表格（请求 ID、路由）把 flex 容器撑破。 */}
      <div className="flex min-w-0 flex-col gap-4">
        <ChartsRow recent={data.usage.recent} />
        <div className="grid gap-4 md:grid-cols-2">
          <ResilienceSection data={data.resilience} />
          <TraceSection recent={data.usage.recent} fetchedAt={fetchedAt} />
        </div>
        <UsageSection usage={data.usage} />
        <MetricsSection text={data.metrics} />
      </div>
    </div>
  )
}

/**
 * 顶部 KPI 带。
 *
 * 五项（请求数 / 累计成本 / 平均延迟 / 总 token / 熔断器）横向排开，之间用
 * **竖线**分隔（`divide-x divide-border/60`），底边一条 `border-b` 与内容区
 * 分开。断点策略：
 *
 * - 窄屏（<640px）两列网格，熔断器独占一行（`col-span-2`）；
 * - `sm` 起三列；
 * - `lg` 起一行五列，分隔线从横向换成竖向。
 *
 * 为什么不用 `<table>`：这五项不是同构数据（前四项是数字、第五项是一组状态
 * 点），表格语义会承诺一个不存在的列结构。
 *
 * 为什么第五项（熔断器）不写成一个大数字：它的值是"几个关闭 / 几个打开"，
 * 硬压成一个总数会丢掉"有没有打开"这个最要紧的信息。
 */
function KpiStrip({ data }: { data: OpsData }) {
  const { usage, resilience } = data
  const breakers = Object.values(resilience.circuit_breakers)
  const openCount = breakers.filter((value) => value === "open").length
  const closedCount = breakers.filter((value) => value === "closed").length
  const halfOpenCount = breakers.length - openCount - closedCount

  const latencies = usage.recent.map((row) => row.latency_ms)
  const averageLatency =
    latencies.length > 0
      ? latencies.reduce((sum, value) => sum + value, 0) / latencies.length
      : null

  return (
    <div
      className={cn(
        // 网格形态负责窄屏（2 列 → sm 3 列），lg 起一行 5 项。
        "grid grid-cols-2 gap-x-6 gap-y-5 border-border/60 border-b pb-5 sm:grid-cols-3",
        "lg:flex lg:items-start lg:gap-0 lg:divide-x lg:divide-border/60"
      )}
    >
      <KpiItem label="请求数" value={formatInt(usage.requests)} />
      <KpiItem label="累计成本" value={formatUsd(usage.cost_usd)} />
      <KpiItem
        label="平均延迟"
        value={averageLatency === null ? "—" : formatMs(averageLatency)}
      />
      <KpiItem label="总 token" value={formatInt(usage.total_tokens)} />
      {/* 熔断器：小屏独占一行（三项读数一行放不下），`sm` 起回一列。 */}
      <div className="col-span-2 min-w-0 sm:col-span-1 lg:flex-1 lg:pl-6">
        <p className="text-[11px] leading-none text-muted-foreground">熔断器</p>
        <p className="mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[12px] leading-none lg:mt-2">
          <span className="inline-flex items-center gap-1.5">
            <span
              className="size-1.5 rounded-full bg-emerald-500"
              aria-hidden="true"
            />
            {formatInt(closedCount)} 关闭
          </span>
          {halfOpenCount > 0 ? (
            <span className="inline-flex items-center gap-1.5 text-blue-500 dark:text-blue-400">
              <span
                className="size-1.5 rounded-full bg-blue-500 dark:bg-blue-400"
                aria-hidden="true"
              />
              {formatInt(halfOpenCount)} 试探
            </span>
          ) : null}
          <span
            className={cn(
              "inline-flex items-center gap-1.5",
              openCount > 0 && "text-red-600 dark:text-red-400"
            )}
          >
            <span
              className={cn(
                "size-1.5 rounded-full",
                openCount > 0 ? "bg-red-500" : "bg-foreground/20"
              )}
              aria-hidden="true"
            />
            {formatInt(openCount)} 打开
          </span>
        </p>
      </div>
    </div>
  )
}

/**
 * KPI 带里的一项：标签在上、数值在下。
 *
 * `lg:flex-1 lg:pl-6` —— 宽屏一行五项均分宽度，第一项不缩进（它的左边缘
 * 要和页面标题对齐），其余项左侧留出竖线的位置。窄屏是网格格子，不缩进。
 */
function KpiItem({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="min-w-0 lg:flex-1 lg:pl-6 lg:first:pl-0">
      <p className="text-[11px] leading-none text-muted-foreground">{label}</p>
      <span className="mt-1.5 block truncate text-[22px] font-medium leading-none tabular-nums tracking-tight">
        {value}
      </span>
    </div>
  )
}

/**
 * 加载骨架：形状照着真实布局走（顶部 KPI 带 + 下方整宽内容），
 * 这样数据到达时不会整页跳一下。
 */
function OpsLoading() {
  return (
    <div className="mt-6 flex flex-col gap-5" aria-busy="true">
      {/* KPI 带骨架：与真实 KPI 带同一套断点（窄屏 2 列 / sm 3 列 / lg 横排）。 */}
      <div className="grid grid-cols-2 gap-x-6 gap-y-5 border-border/60 border-b pb-5 sm:grid-cols-3 lg:flex lg:gap-0 lg:divide-x lg:divide-border/60">
        {Array.from({ length: 5 }).map((_, index) => (
          <div
            className="flex min-w-0 flex-col gap-2 lg:flex-1 lg:pl-6 lg:first:pl-0"
            key={index}
          >
            <Skeleton className="h-2.5 w-12 rounded-md" />
            <Skeleton className="h-5 w-20 rounded-md" />
          </div>
        ))}
      </div>
      <div className="flex min-w-0 flex-col gap-4">
        <div className="grid gap-4 md:grid-cols-2">
          <Skeleton className="h-[16rem] w-full rounded-2xl" />
          <Skeleton className="h-[16rem] w-full rounded-2xl" />
        </div>
        <div className="grid gap-4 md:grid-cols-2">
          <Skeleton className="h-[13rem] w-full rounded-2xl" />
          <Skeleton className="h-[13rem] w-full rounded-2xl" />
        </div>
        <Skeleton className="h-[18rem] w-full rounded-2xl" />
        <Skeleton className="h-[14rem] w-full rounded-2xl" />
      </div>
    </div>
  )
}

/**
 * 「使用量与账单」的两张表：按模型 / 最近调用。
 *
 * 三张图（KPI、成本曲线、延迟曲线）回答"整体怎么样"，两张表回答"具体是谁"：
 * 模型表看钱花在哪个模型上，最近调用表看刚才那几次的请求 ID、路由与耗时。
 * 两张表都是**滚动区里的一张小表**，不是卡片列表 —— 每行加边框和圆角会在
 * 40rem 宽的内容区里堆出一片竖线（`DESIGN.md` 规则 2：不要第三档表面）。
 *
 * ## 窄屏按优先级砍列
 *
 * 单元格都是 `whitespace-nowrap`，390px 下「最近调用」7 列必然横向溢出，
 * 露出来的横向滚动条还会把最右的成本列推出视口 —— 而成本是这个分区的主角。
 * 所以次要比列挂 `hidden sm:table-cell`（`token 入 / 出` 到 `md` 才出现）：
 * 窄屏只剩「时间 / 路由 / 延迟 / 成本」，全在视口内。
 */

import { StateEmpty } from "@/components/state"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import type {
  BalanceOverview,
  ModelUsage,
  RecentUsage,
  UsageSnapshot,
} from "@/lib/api"
import { formatInt, formatMs, formatUnixTime } from "@/lib/format"

import { costText } from "@/features/usage/use-usage-data"

/**
 * 路由 → 人话。
 *
 * 只在本文件用，所以写成本地常量：`.tsx` 里导出非组件会触发
 * `react-refresh/only-export-components`（基线 10 warnings 一条都不能加）。
 * 后端新增端点时这里落空，`routeLabel()` 会退化成原始路径 —— 显示 `/v1/x`
 * 也比显示"未知"有用。
 */
const ROUTE_LABELS: Record<string, string> = {
  "/v1/chat/completions": "对话",
  "/v1/extract": "抽取",
  "/v1/search": "检索",
  "/v1/ask": "问答",
  "/v1/documents": "上传",
}

/**
 * 明细表只列最近 20 条。
 *
 * 后端默认 `snapshot(recent=20)`，本分区请求 200 条是为了画曲线；表再列 200
 * 行只是把弹窗拉成一条长卷，读完的人也不会多。20 条大约是一屏半。
 */
const RECENT_ROWS = 20

function routeLabel(route: string): string {
  return ROUTE_LABELS[route] ?? route
}

/**
 * `created_at` 是后端刚加的字段，旧快照里可能还没有。
 *
 * 类型上是必填的 `number`，但链路两头并行开发，运行期拿到 `undefined` 不该
 * 变成 1970 年。缺字段就说缺字段。
 */
function timeCell(value: number | undefined): string {
  return value === undefined ? "—" : formatUnixTime(value)
}

function ModelRows({ byModel }: { byModel: Record<string, ModelUsage> }) {
  // 钱多的在上面；都免费（本地模型）时按调用次数排，次数才是有信息量的那个。
  const rows = Object.entries(byModel)
    .map(([model, item]) => ({ model, ...item }))
    .sort((a, b) => b.cost_usd - a.cost_usd || b.requests - a.requests)

  if (rows.length === 0) {
    return (
      <StateEmpty
        title="还没有模型调用"
      />
    )
  }

  return (
    <Table className="text-[12.5px]">
      <TableHeader>
        <TableRow>
          <TableHead className="h-7">模型</TableHead>
          <TableHead className="h-7 text-right">次数</TableHead>
          <TableHead className="hidden h-7 text-right sm:table-cell">
            token 入 / 出
          </TableHead>
          <TableHead className="h-7 text-right">成本</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody className="divide-y divide-border/60">
        {rows.map((row) => (
          <TableRow key={row.model}>
            <TableCell className="py-1.5">
              {/* 模型名可能很长（带 provider 前缀），截断但保留完整名的 tooltip。 */}
              <span
                title={row.model}
                className="block max-w-[15rem] truncate font-mono text-[11px]"
              >
                {row.model}
              </span>
            </TableCell>
            <TableCell className="py-1.5 text-right tabular-nums">
              {formatInt(row.requests)}
            </TableCell>
            <TableCell className="hidden py-1.5 text-right tabular-nums text-muted-foreground sm:table-cell">
              {formatInt(row.prompt_tokens)} / {formatInt(row.completion_tokens)}
            </TableCell>
            <TableCell className="py-1.5 text-right tabular-nums">
              {costText(
                row.cost_usd,
                row.prompt_tokens + row.completion_tokens,
                row.cost_source
              )}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}

function RecentRows({ recent }: { recent: RecentUsage[] }) {
  // 后端按调用先后追加，最新的在尾部；这里倒过来，最新一行在最上面。
  const rows = recent.slice(-RECENT_ROWS).reverse()

  if (rows.length === 0) {
    return (
      <StateEmpty
        title="还没有调用记录"
      />
    )
  }

  return (
    <Table className="text-[12.5px]">
      <TableHeader>
        <TableRow>
          <TableHead className="h-7">时间</TableHead>
          <TableHead className="h-7">路由</TableHead>
          <TableHead className="hidden h-7 sm:table-cell">模型</TableHead>
          <TableHead className="hidden h-7 text-right md:table-cell">
            token 入 / 出
          </TableHead>
          <TableHead className="h-7 text-right">延迟</TableHead>
          <TableHead className="h-7 text-right">成本</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody className="divide-y divide-border/60">
        {rows.map((row, index) => (
          // request_id 不是唯一键：`/v1/extract` 重试会给同一个 request_id
          // 记两行，所以 key 必须带位置，否则 React 会合并行内容。
          <TableRow key={`${row.request_id}-${index}`}>
            <TableCell className="py-1.5 font-mono text-[11px] tabular-nums text-muted-foreground">
              {timeCell(row.created_at)}
            </TableCell>
            <TableCell className="py-1.5">{routeLabel(row.route)}</TableCell>
            <TableCell className="hidden py-1.5 sm:table-cell">
              <span
                title={row.model}
                className="block max-w-[11rem] truncate font-mono text-[11px]"
              >
                {row.model}
              </span>
            </TableCell>
            <TableCell className="hidden py-1.5 text-right tabular-nums text-muted-foreground md:table-cell">
              {formatInt(row.prompt_tokens)} / {formatInt(row.completion_tokens)}
            </TableCell>
            <TableCell className="py-1.5 text-right tabular-nums">
              {formatMs(row.latency_ms)}
            </TableCell>
            <TableCell className="py-1.5 text-right tabular-nums">
              {costText(row.cost_usd, row.total_tokens, row.cost_source)}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}

/** `87.5` + `usd` → `$87.50`；与设置页那个同名函数一致，不换算汇率。 */
function money(amount: number, unit: string): string {
  return `${unit === "cny" ? "¥" : "$"}${amount.toFixed(2)}`
}

/**
 * 余额块（W13）。
 *
 * 数据来自 `data/balance.sqlite3` 的快照，**不打外部接口**：页面加载时现查
 * N 家就是 N 个 8 秒超时，想刷新余额去设置页点「余额」。
 *
 * 两个精度必须分开写，否则会给出一个看起来精确、其实混了别的请求的数：
 * 「近 N 小时」用窗口首尾差（把并发合计进去，可信）；单次 before/after 在并发
 * 时互相污染，只标 `≈`。
 */
export function UsageBalance({
  balance,
}: {
  balance: BalanceOverview | null
}) {
  if (balance === null) {
    return null
  }

  const rows = balance.providers
  if (rows.length === 0) {
    return (
      <section className="min-w-0">
        <h3 className="mb-1 text-[13.5px] font-medium tracking-tight">余额</h3>
        <p className="text-[11px] leading-relaxed text-muted-foreground">
          还没有配置余额查询：设置 → 模型提供商 → 编辑 → 余额查询（可选）
        </p>
      </section>
    )
  }

  return (
    <section className="min-w-0">
      <h3 className="mb-1 text-[13.5px] font-medium tracking-tight">余额</h3>
      <Table className="text-[12.5px]">
        <TableHeader>
          <TableRow>
            <TableHead className="h-7">提供商</TableHead>
            <TableHead className="h-7 text-right">余额</TableHead>
            <TableHead className="h-7 text-right">
              近 {formatInt(balance.window_hours)} 小时
            </TableHead>
            <TableHead className="hidden h-7 text-right sm:table-cell">
              采样
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody className="divide-y divide-border/60">
          {rows.map((row) => (
            <TableRow key={row.provider_id}>
              <TableCell className="py-1.5">
                <span className="block max-w-[15rem] truncate text-[12px]">
                  {row.label}
                </span>
                <span className="font-mono text-[11px] text-muted-foreground">
                  {row.provider_id}
                </span>
              </TableCell>
              <TableCell className="py-1.5 text-right tabular-nums">
                {row.latest_amount === null
                  ? "未采集"
                  : money(row.latest_amount, row.unit)}
              </TableCell>
              <TableCell className="py-1.5 text-right tabular-nums">
                {row.window.spent === null
                  ? "—"
                  : row.window.recharged
                    ? "窗口内充值过"
                    : money(row.window.spent, row.unit)}
              </TableCell>
              <TableCell className="hidden py-1.5 text-right tabular-nums text-muted-foreground sm:table-cell">
                {formatInt(row.window.samples)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
        窗口值是首尾差（并发请求已合计进去）；逐请求的 before/after 差值是近似，
        并发时会互相污染。
      </p>
    </section>
  )
}

/** 两张表上下排，每张自带标题与可能的空态。 */
export function UsageTables({ usage }: { usage: UsageSnapshot }) {
  return (
    <div className="flex min-w-0 flex-col gap-6">
      <section className="min-w-0">
        <h3 className="mb-1 text-[13.5px] font-medium tracking-tight">
          按模型
        </h3>
        <ModelRows byModel={usage.by_model} />
      </section>
      <section className="min-w-0">
        <h3 className="mb-1 text-[13.5px] font-medium tracking-tight">
          最近调用
        </h3>
        <RecentRows recent={usage.recent} />
      </section>
    </div>
  )
}

/**
 * 「使用量与账单」的 KPI 带。
 *
 * ## 为什么是一条带，不是六张卡
 *
 * 这六项是**同一份账本的不同切面**（次数 / 金额 / token / 缓存 / 延迟 / 熔断），
 * 读者是横扫一眼拿读数，不是逐个点开看。分成六张带边框的卡会暗示"六个独立
 * 的东西"，也会在设置弹窗约 40rem 的宽度里塞进六道描边 —— 那是 `DESIGN.md`
 * 规则 2 明确禁止的第三档表面。
 *
 * 但设置弹窗的内容区只有约 640px（面板 56rem 减掉 13rem 导航栏与两侧
 * padding），六格并排每格只剩约 106px —— `$0.00000420` 在 22px 字号下要 130px，
 * 六格的值会全部被截成 `$0....`。所以最终形态是**三列网格、两行排完**
 * （窄屏两列三行），格与格之间只靠 `gap` 留白。
 *
 * 不用 `divide-x`：多行网格里的竖分隔线只在第一行成立，第二行没有对应的线，
 * 看起来像"分隔线画到一半断了"，比不画更容易误读。
 *
 * ## 数字的规矩
 *
 * 值是唯一允许 `font-medium` 的地方（规则 3 的例外只给"真正需要强调的数字"），
 * 且必须 `tabular-nums` —— 刷新后位数变化时，六格的基线不能跟着跳。
 */

import {
  formatInt,
  formatMs,
  formatPct,
} from "@/lib/format"
import { Skeleton } from "@/components/ui/skeleton"
import { cn } from "cn"

import { costText, type UsageState } from "@/features/usage/use-usage-data"

/** 一格：微标签 + 大数字 + 一行可选的数据注解。 */
function KpiCell({
  label,
  value,
  note,
  danger,
  loading,
}: {
  label: string
  value: string
  note?: string
  danger?: boolean
  loading?: boolean
}) {
  return (
    <div className="min-w-0">
      {loading ? (
        <>
          <Skeleton className="h-2.5 w-12" />
          <Skeleton className="mt-2 h-5 w-20" />
        </>
      ) : (
        <>
          <p className="text-[11px] leading-none text-muted-foreground">
            {label}
          </p>
          <span
            className={cn(
              "mt-1.5 block truncate text-[22px] font-medium leading-none tabular-nums tracking-tight",
              danger && "text-red-600 dark:text-red-400"
            )}
            title={value}
          >
            {value}
          </span>
          {/* 固定行高：六格说明有长有短，缺一行会让下面的内容跟着错位。 */}
          {note ? (
            <p
              className="mt-1 h-3 truncate text-[11px] leading-none text-muted-foreground/60"
              title={note}
            >
              {note}
            </p>
          ) : (
            <span className="mt-1 block h-3" aria-hidden />
          )}
        </>
      )}
    </div>
  )
}

/**
 * KPI 带本体。
 *
 * 三态都渲染这条带：`loading` 用同形骨架（换数据时不跳），`error` 显示 `—`
 * （数字拿不到就说拿不到，不要留上一轮的旧值让人以为是最新的）。
 */
export function UsageKpiStrip({ state }: { state: UsageState }) {
  const loading = state.phase === "loading"
  const ready = state.phase === "ready" ? state.data : null

  const usage = ready?.usage ?? null
  // 拿到数据才允许写结论性说明（见文件头的 error 态说明）。
  const hasData = ready !== null
  const breakers = Object.values(ready?.resilience.circuit_breakers ?? {})
  const openBreakers = breakers.filter((value) => value === "open").length
  const closedBreakers = breakers.filter((value) => value === "closed").length
  const halfOpenBreakers = breakers.filter(
    (value) => value === "half_open"
  ).length

  // 平均延迟取自最近明细；没有明细（新进程、还没调用过）时无可平均。
  const latencies = (usage?.recent ?? []).map((row) => row.latency_ms)
  const averageLatency =
    latencies.length > 0
      ? latencies.reduce((sum, value) => sum + value, 0) / latencies.length
      : null

  const promptTokens = usage?.prompt_tokens ?? 0
  const cachedTokens = usage?.cached_tokens ?? 0
  const cacheRate =
    cachedTokens > 0 && promptTokens > 0 ? cachedTokens / promptTokens : null

  return (
    <div className="grid grid-cols-2 gap-x-8 gap-y-5 sm:grid-cols-3">
      <KpiCell
        label="请求数"
        loading={loading}
        value={usage ? formatInt(usage.requests) : "—"}
      />
      <KpiCell
        label="累计成本"
        loading={loading}
        value={
          usage ? costText(usage.cost_usd, usage.total_tokens) : "—"
        }
        note={
          !hasData
            ? undefined
            : usage && usage.cost_usd === 0 && usage.total_tokens > 0
              ? "价格表未收录这些模型"
              : undefined
        }
      />
      <KpiCell
        label="总 token"
        loading={loading}
        value={usage ? formatInt(usage.total_tokens) : "—"}
        note={
          usage
            ? `入 ${formatInt(usage.prompt_tokens)} · 出 ${formatInt(usage.completion_tokens)}`
            : undefined
        }
      />
      <KpiCell
        label="缓存命中"
        loading={loading}
        value={cacheRate === null ? "—" : formatPct(cacheRate)}
        note={
          !hasData
            ? undefined
            : cachedTokens > 0
              ? `${formatInt(cachedTokens)} 个 token 走缓存`
              : undefined
        }
      />
      <KpiCell
        label="平均延迟"
        loading={loading}
        value={averageLatency === null ? "—" : formatMs(averageLatency)}
        note={
          !hasData
            ? undefined
            : latencies.length > 0
              ? `最近 ${formatInt(latencies.length)} 次`
              : undefined
        }
      />
      <KpiCell
        label="熔断器"
        loading={loading}
        value={
          hasData
            ? `${formatInt(openBreakers)} 开 / ${formatInt(breakers.length)} 个`
            : "—"
        }
        note={
          !hasData
            ? undefined
            : breakers.length === 0
              ? undefined
              : `正常 ${formatInt(closedBreakers)} · 试探 ${formatInt(halfOpenBreakers)}`
        }
        // 颜色只标状态：有熔断才是红，全关着就用默认前景色。
        danger={openBreakers > 0}
      />
    </div>
  )
}

/**
 * 系统页（只读）。
 *
 * ## 这一页回答什么
 *
 * 「这个网关现在是什么状态」：健康检查、鉴权开关、工作目录、熔断与超时预算。
 * 全是**只读**读数 —— 改配置要回聊天页（设置弹窗），这一页不提供任何按钮。
 *
 * 版式照 new-api 的「系统信息」页：左侧分组导航 + 右侧平铺的两列「标签 + 值」。
 * 我们只有一页，所以把分组压成两张面板，但保留了「标签在上、值在下、同排两列」
 * 的密度 —— 一屏能读完，不用滚。
 *
 * ## 为什么把熔断器一个个列出来
 *
 * `/admin/resilience` 的 `circuit_breakers` 是 `{provider: state}` 的映射，
 * state 是 `closed` / `open` / `half-open`。只显示「N 个开着」会让排查
 * 停在「哪个开着」这一步；按行铺出来才是一眼能定位的。
 *
 * ## 工作目录为什么要显示 state
 *
 * `missing` 与 `unset` 是两件事（配过但没了 / 从来没配），
 * 合并显示会让人重配一遍还搞不清为什么模型读不到文件。
 */

import { useEffect, useState } from "react"

import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import {
  PageHeader,
  Panel,
  StatCard,
  StatCardRow,
} from "@/features/console/console-ui"
import {
  ApiError,
  fetchHealth,
  fetchResilience,
  fetchWorkingDirectory,
  type HealthPayload,
  type ResilienceSnapshot,
  type WorkingDirectoryResponse,
} from "@/lib/api"
import { formatInt, formatUnixTime } from "@/lib/format"
import { cn } from "@/lib/utils"

type SystemData = {
  health: HealthPayload
  directory: WorkingDirectoryResponse
  resilience: ResilienceSnapshot
}

type SystemState =
  | { phase: "loading" }
  | { phase: "ready"; data: SystemData; fetchedAt: number }
  | { phase: "error"; error: ApiError }

const DIRECTORY_LABELS: Record<WorkingDirectoryResponse["state"], string> = {
  ok: "已配置且存在",
  missing: "配过，但目录不在了",
  unset: "从未配置",
}

/** 熔断器状态 → 文案。未知状态原样显示，不装作认识。 */
const BREAKER_LABELS: Record<string, string> = {
  closed: "正常",
  "half-open": "半开（试探中）",
  open: "已熔断",
}

/** 熔断器状态 → 色点。`closed` 绿、`half-open` 琥珀、其余（`open`）红。 */
function breakerDotClass(state: string): string {
  if (state === "closed") {
    return "bg-emerald-500"
  }
  if (state === "half-open") {
    return "bg-amber-500"
  }
  return "bg-red-500"
}

function useSystem() {
  const [state, setState] = useState<SystemState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    Promise.all([
      fetchHealth(controller.signal),
      fetchWorkingDirectory(controller.signal),
      fetchResilience(controller.signal),
    ])
      .then(([health, directory, resilience]) => {
        if (!cancelled) {
          setState({
            phase: "ready",
            data: { health, directory, resilience },
            fetchedAt: Date.now(),
          })
        }
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        if (error instanceof ApiError && error.code === "aborted") {
          return
        }
        setState({
          phase: "error",
          error:
            error instanceof ApiError
              ? error
              : new ApiError("network_error", "无法连接到后端服务"),
        })
      })

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [nonce])

  const refresh = () => {
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }

  return { state, refresh }
}

/** 一格读数：标签小字 + 值。两列网格里每格一个。 */
function Field({
  label,
  children,
  hint,
}: {
  label: string
  children: React.ReactNode
  hint?: string
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <p className="text-[11px] leading-none text-muted-foreground">{label}</p>
      <div className="min-w-0 text-[13px] leading-relaxed break-words">{children}</div>
      {hint === undefined ? null : (
        <p className="text-[11px] leading-relaxed text-muted-foreground">{hint}</p>
      )}
    </div>
  )
}

export function SystemPage() {
  const { state, refresh } = useSystem()
  const busy = state.phase === "loading"
  const fetchedAt = state.phase === "ready" ? state.fetchedAt : null

  const data = state.phase === "ready" ? state.data : null
  const breakers = data === null ? [] : Object.entries(data.resilience.circuit_breakers)
  const dangerBreakers = breakers.filter(([, value]) => value !== "closed").length

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PageHeader
        title="系统"
        description="健康检查、鉴权开关、工作目录与韧性预算。只读：改配置要回聊天页的设置弹窗。"
        actions={
          <>
            {fetchedAt === null ? null : (
              <span className="text-[11px] text-muted-foreground">
                更新于 {formatUnixTime(Math.floor(fetchedAt / 1000))}
              </span>
            )}
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 px-2.5 text-[11px]"
              onClick={refresh}
              disabled={busy}
            >
              刷新
            </Button>
          </>
        }
      />

      {state.phase === "loading" ? (
        <StateLoading rows={5} />
      ) : state.phase === "error" ? (
        <StateError error={state.error} onRetry={refresh} />
      ) : data === null ? null : (
        <>
          <StatCardRow>
            <StatCard label="版本" value={data.health.version} hint="lab 包版本" />
            <StatCard label="服务" value={data.health.service} hint="进程标识" />
            <StatCard
              label="鉴权"
              value={data.health.auth_required ? "需要令牌" : "未开启"}
              hint="决定控制台是否弹令牌门"
            />
            <StatCard
              label="熔断中"
              value={`${formatInt(dangerBreakers)} / ${formatInt(breakers.length)}`}
              hint="非 closed 的渠道数"
              danger={dangerBreakers > 0}
            />
          </StatCardRow>

          <Panel title="运行状态" description="进程自己报的读数">
            <div className="grid min-w-0 gap-x-8 gap-y-4 sm:grid-cols-2">
              <Field label="健康检查">
                <span className="font-mono">{data.health.status}</span>
              </Field>
              <Field
                label="工作目录"
                hint={
                  data.directory.state === "ok"
                    ? undefined
                    : "配过但目录不在了要重配；从未配置是另一回事"
                }
              >
                <span className="font-mono text-[12px]">
                  {data.directory.working_directory ?? "—"}
                </span>
                <span
                  className={cn(
                    "ml-2 text-[11px]",
                    data.directory.state === "ok"
                      ? "text-muted-foreground"
                      : "text-amber-600 dark:text-amber-400"
                  )}
                >
                  {DIRECTORY_LABELS[data.directory.state]}
                </span>
              </Field>
              {data.directory.problem === null ? null : (
                <Field label="设置文件">
                  <span className="text-[11px] text-red-600 dark:text-red-400">
                    {data.directory.problem}
                  </span>
                </Field>
              )}
              <Field label="并发上限" hint="同时打到上游的请求数">
                <span className="font-mono tabular-nums">
                  {formatInt(data.resilience.concurrency.max_concurrency)}
                </span>
              </Field>
              <Field label="当前在飞">
                <span className="font-mono tabular-nums">
                  {formatInt(data.resilience.concurrency.in_flight)}
                </span>
              </Field>
              <Field label="排队超时">
                <span className="font-mono tabular-nums">
                  {data.resilience.concurrency.queue_timeout_s} s
                </span>
              </Field>
              <Field label="连接 / 读取超时" hint="读超时会随响应体大小动态放宽">
                <span className="font-mono tabular-nums">
                  {data.resilience.timeouts.connect_s} s / {data.resilience.timeouts.read_s} s
                </span>
              </Field>
            </div>
          </Panel>

          <Panel
            title="熔断器"
            description="每个渠道一个；非「正常」的那些就是现在会被跳过的"
            flush
          >
            {breakers.length === 0 ? (
              <p className="px-4 py-8 text-[11px] leading-relaxed text-muted-foreground">
                还没有熔断器状态。一次请求打到某个渠道之后才会出现。
              </p>
            ) : (
              <ul className="divide-y divide-border/60">
                {breakers.map(([name, value]) => (
                  <li
                    key={name}
                    className="flex items-center justify-between gap-3 px-4 py-2.5 text-[13px]"
                  >
                    <span className="flex min-w-0 items-center gap-2">
                      <span
                        className={cn("size-1.5 shrink-0 rounded-full", breakerDotClass(value))}
                        aria-hidden="true"
                      />
                      <span className="font-mono text-[12px]">{name}</span>
                    </span>
                    <span className="shrink-0 text-[11px] text-muted-foreground">
                      {BREAKER_LABELS[value] ?? value}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Panel>

          <Panel title="这些数字的边界">
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              全部来自进程内状态：重启归零，且与 Prometheus 的累计口径不同
              （后者跨重启保留，按 scrape 间隔取样）。要「跨重启的历史」看日志页，
              要「跨重启的趋势」接 Prometheus。
            </p>
          </Panel>
        </>
      )}
    </div>
  )
}

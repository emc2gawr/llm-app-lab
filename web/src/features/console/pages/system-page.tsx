/**
 * 系统页（P1，只读）。
 *
 * ## 这一页回答什么
 *
 * 「这个网关现在是什么状态」：健康检查、鉴权开关、工作目录、熔断与超时预算。
 * 全是**只读**读数 —— 改配置在 P2，管理动作在 P3，这一页不提供任何按钮。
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
 * 合并显示会让人重配一遍还搞不清为什么模型读不到文件 —— 接口特意分开，
 * 这里也必须分开写。
 */

import { useEffect, useState, type ReactNode } from "react"

import { StateError, StateLoading } from "@/components/state"
import {
  ConsoleSection,
  ConsoleToolbar,
  StatPill,
  StatPillRow,
} from "@/features/console/console-blocks"
import { ConsolePage } from "@/features/console/console-page"
import {
  ApiError,
  fetchHealth,
  fetchResilience,
  fetchWorkingDirectory,
  type HealthPayload,
  type ResilienceSnapshot,
  type WorkingDirectoryResponse,
} from "@/lib/api"
import { formatInt } from "@/lib/format"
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

/** 熔断器状态 → 状态点 + 文案。未知状态原样显示，不装作认识。 */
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

function InfoRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 items-baseline justify-between gap-4 border-t border-border/60 py-2 first:border-t-0 first:pt-0">
      <span className="shrink-0 text-[11px] text-muted-foreground">{label}</span>
      <span className="min-w-0 text-right text-[12.5px]">{children}</span>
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
    <ConsolePage title="系统" hint="只读 · 改配置在 P2">
      <div className="flex flex-col gap-6">
        <ConsoleToolbar
          description="健康检查、鉴权开关、工作目录与韧性预算。这一页只读：改配置在 P2，管理动作在 P3。"
          busy={busy}
          onRefresh={refresh}
          fetchedAt={fetchedAt}
        />

        {state.phase === "loading" ? (
          <StateLoading rows={5} />
        ) : state.phase === "error" ? (
          <StateError error={state.error} onRetry={refresh} />
        ) : data === null ? null : (
          <>
            <StatPillRow>
              <StatPill label="版本" value={data.health.version} />
              <StatPill label="服务" value={data.health.service} />
              <StatPill
                label="鉴权"
                value={data.health.auth_required ? "需要令牌" : "未开启"}
              />
              <StatPill
                label="熔断中"
                value={`${formatInt(dangerBreakers)} / ${formatInt(breakers.length)}`}
                tone={dangerBreakers > 0 ? "danger" : "muted"}
              />
            </StatPillRow>

            <ConsoleSection title="运行状态" divided={false}>
              <InfoRow label="健康检查">
                <span className="font-mono">{data.health.status}</span>
              </InfoRow>
              <InfoRow label="工作目录">
                <span className="font-mono text-[11.5px]">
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
              </InfoRow>
              {data.directory.problem === null ? null : (
                <InfoRow label="设置文件">
                  <span className="text-[11px] text-red-600 dark:text-red-400">
                    {data.directory.problem}
                  </span>
                </InfoRow>
              )}
            </ConsoleSection>

            <ConsoleSection title="韧性" hint="来自 /admin/resilience">
              <div className="grid min-w-0 gap-6 lg:grid-cols-2">
                <div className="min-w-0">
                  <p className="mb-2 text-[11px] text-muted-foreground">熔断器</p>
                  {breakers.length === 0 ? (
                    <p className="text-[11px] text-muted-foreground">
                      还没有渠道的熔断记录。
                    </p>
                  ) : (
                    <ul className="flex min-w-0 flex-col">
                      {breakers.map(([name, value]) => (
                        <li
                          key={name}
                          className="flex items-center justify-between gap-3 border-t border-border/60 py-1.5 first:border-t-0"
                        >
                          <span className="flex min-w-0 items-center gap-2">
                            <span
                              aria-hidden="true"
                              className={cn(
                                "size-1.5 shrink-0 rounded-full",
                                breakerDotClass(value)
                              )}
                            />
                            <span className="truncate font-mono text-[11.5px]">
                              {name}
                            </span>
                          </span>
                          <span className="shrink-0 text-[11px] text-muted-foreground">
                            {BREAKER_LABELS[value] ?? value}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                <div className="min-w-0">
                  <p className="mb-2 text-[11px] text-muted-foreground">
                    并发与超时
                  </p>
                  <InfoRow label="并发上限">
                    <span className="font-mono tabular-nums">
                      {formatInt(data.resilience.concurrency.max_concurrency)}
                    </span>
                  </InfoRow>
                  <InfoRow label="当前在飞">
                    <span className="font-mono tabular-nums">
                      {formatInt(data.resilience.concurrency.in_flight)}
                    </span>
                  </InfoRow>
                  <InfoRow label="排队超时">
                    <span className="font-mono tabular-nums">
                      {formatInt(data.resilience.concurrency.queue_timeout_s)} s
                    </span>
                  </InfoRow>
                  <InfoRow label="连接 / 读取超时">
                    <span className="font-mono tabular-nums">
                      {formatInt(data.resilience.timeouts.connect_s)} s /{" "}
                      {formatInt(data.resilience.timeouts.read_s)} s
                    </span>
                  </InfoRow>
                </div>
              </div>
            </ConsoleSection>

            <p className="text-[11px] leading-relaxed text-muted-foreground">
              这些读数是进程内的：重启归零，与 Prometheus 的累计口径也不是同一份
              （`/metrics` 那边的 QPS / P95 用它自己的 rate 计算）。
            </p>
          </>
        )}
      </div>
    </ConsolePage>
  )
}

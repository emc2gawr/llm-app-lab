/**
 * 渠道页：清单 + 新建 / 编辑 / 删除 / 余额 / 测试。
 * 删除用行内确认带（菜单「删除」是第一次、确认带是第二次），不为一个确认框引入 alert-dialog 的体积。
 */

import { Fragment, lazy, Suspense, useState } from "react"
import { EllipsisIcon, LoaderCircleIcon, PlusIcon } from "lucide-react"
import { toast } from "sonner"

import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  EmptyState,
  PageHeader,
  Panel,
  StatCard,
  StatCardRow,
  TD_CLASS,
  TH_CLASS,
} from "@/features/console/console-ui"
import { useConsoleProviders } from "@/features/console/use-console-providers"
import {
  balancePresetLabel,
  moneyText,
  protocolLabel,
} from "@/features/provider-form/labels"
import { messageOf } from "@/features/provider-form/utils"
import { StatusDot } from "@/features/settings/settings-chrome"
import {
  ApiError,
  deleteProvider,
  fetchProviderBalance,
  reorderProviders,
  type ProviderBalanceOverview,
  type ProviderPublic,
} from "@/lib/api"
import { formatInt, formatUnixTime } from "@/lib/format"
import { cn } from "@/lib/utils"

/** 写表单是独立 chunk：不点按钮就不下载。 */
const ProviderWriteSheet = lazy(async () => {
  const module = await import("@/features/console/provider-write")
  return { default: module.ProviderWriteSheet }
})

/** 测试面板同理：只有点了「测试连通性」才下载。 */
const ProviderTestSheet = lazy(async () => {
  const module = await import("@/features/console/provider-test")
  return { default: module.ProviderTestSheet }
})

/** 表格里先露几个模型，其余折成「+N」。 */
const VISIBLE_MODELS = 3

/** 单行的余额探测状态。默认 `idle`：不点不发。 */
type ProbeState =
  | { phase: "idle" }
  | { phase: "loading" }
  | { phase: "ready"; amount: number; unit: string; at?: number }
  | { phase: "failed"; message: string }

function probeMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.message
  }
  return "连不上后端"
}

export function ProvidersPage() {
  const { state, refresh, discoverSaved, discoverDraft } = useConsoleProviders()
  const [writing, setWriting] = useState<
    { mode: "create" } | { mode: "edit"; provider: ProviderPublic } | null
  >(null)
  const [deleting, setDeleting] = useState<ProviderPublic | null>(null)
  const [deletingId, setDeletingId] = useState<string | null>(null)
  const [testing, setTesting] = useState<ProviderPublic | null>(null)
  const [probes, setProbes] = useState<Record<string, ProbeState>>({})
  /** 正在重排的那家；非空时禁用全部行内操作，避免叠着两次写。 */
  const [reordering, setReordering] = useState<string | null>(null)

  const busy = state.phase === "loading"
  const fetchedAt = state.phase === "ready" ? state.fetchedAt : null

  const providers = state.phase === "ready" ? state.data.providers.providers : []
  const withKey = providers.filter((provider) => provider.has_key).length
  const withBalance = providers.filter((provider) => provider.balance !== null).length
  const totalModels = providers.reduce(
    (sum, provider) => sum + provider.models.length,
    0
  )

  function overviewOf(providerId: string): ProviderBalanceOverview | null {
    if (state.phase !== "ready" || state.data.balance === null) {
      return null
    }
    return (
      state.data.balance.providers.find((row) => row.provider_id === providerId) ?? null
    )
  }

  /** 上移 / 下移一位：提交整份 id 顺序（幂等），后端原样写回 `providers.json`，`/v1/models` 与模型选择器下次取数跟着变。 */
  async function moveProvider(provider: ProviderPublic, delta: number) {
    const ids = providers.map((item) => item.id)
    const from = ids.indexOf(provider.id)
    const to = from + delta
    if (from < 0 || to < 0 || to >= ids.length) {
      return
    }
    const next = [...ids]
    next.splice(to, 0, next.splice(from, 1)[0])
    setReordering(provider.id)
    try {
      await reorderProviders(next)
      refresh()
    } catch (error) {
      toast.error(messageOf(error))
    } finally {
      setReordering(null)
    }
  }

  async function probeBalance(provider: ProviderPublic) {
    setProbes((current) => ({ ...current, [provider.id]: { phase: "loading" } }))
    try {
      const reading = await fetchProviderBalance(provider.id)
      if (reading.ok && reading.amount !== undefined && reading.unit !== undefined) {
        setProbes((current) => ({
          ...current,
          [provider.id]: {
            phase: "ready",
            amount: reading.amount ?? 0,
            unit: reading.unit ?? "",
            at: reading.at,
          },
        }))
        return
      }
      setProbes((current) => ({
        ...current,
        [provider.id]: { phase: "failed", message: reading.detail ?? "没有读到余额" },
      }))
    } catch (error: unknown) {
      setProbes((current) => ({
        ...current,
        [provider.id]: { phase: "failed", message: probeMessage(error) },
      }))
    }
  }

  async function remove(provider: ProviderPublic) {
    setDeletingId(provider.id)
    try {
      await deleteProvider(provider.id)
      toast.success(`已删除渠道 ${provider.id}`)
      setDeleting(null)
      refresh()
    } catch (error: unknown) {
      toast.error(messageOf(error))
    } finally {
      setDeletingId(null)
    }
  }

  const createButton = (
    <Button
      type="button"
      size="sm"
      className="h-7 bg-foreground px-2.5 text-[11px] text-background hover:bg-foreground/90"
      disabled={state.phase !== "ready"}
      onClick={() => {
        setWriting({ mode: "create" })
      }}
    >
      <PlusIcon className="size-3.5" aria-hidden="true" />
      新建渠道
    </Button>
  )

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PageHeader
        title="渠道"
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
            {createButton}
          </>
        }
      />

      {state.phase === "loading" ? (
        <StateLoading rows={5} />
      ) : state.phase === "error" ? (
        <StateError error={state.error} onRetry={refresh} />
      ) : (
        <>
          <StatCardRow>
            <StatCard label="渠道" value={formatInt(providers.length)} />
            <StatCard
              label="已配置密钥"
              value={formatInt(withKey)}
              danger={withKey < providers.length}
            />
            <StatCard
              label="可查余额"
              value={formatInt(withBalance)}
            />
            <StatCard
              label="模型总数"
              value={formatInt(totalModels)}
            />
          </StatCardRow>

          <Panel
            title="渠道清单"
            flush
          >
            {providers.length === 0 ? (
              <div className="px-4 py-10">
                <EmptyState
                  icon={<PlusIcon className="size-4" />}
                  title="还没有配置任何渠道"
                />
              </div>
            ) : (
              <div className="min-w-0 overflow-x-auto">
                <table className="w-full min-w-[52rem] border-collapse">
                  <thead className="bg-foreground/[0.03]">
                    <tr>
                      <th className={TH_CLASS}>渠道</th>
                      <th className={TH_CLASS}>协议</th>
                      <th className={TH_CLASS}>模型</th>
                      <th className={TH_CLASS}>密钥</th>
                      <th className={TH_CLASS}>余额</th>
                      <th className={cn(TH_CLASS, "w-10 text-right")}>操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {providers.map((provider, index) => {
                      const probe = probes[provider.id] ?? { phase: "idle" }
                      const overview = overviewOf(provider.id)
                      const latest =
                        probe.phase === "ready"
                          ? { amount: probe.amount, unit: probe.unit, at: probe.at }
                          : overview !== null && overview.latest_amount !== null
                            ? {
                                amount: overview.latest_amount,
                                unit: overview.unit,
                                at: overview.latest_at ?? undefined,
                              }
                            : null
                      const visibleModels = provider.models.slice(0, VISIBLE_MODELS)
                      const hiddenModels = provider.models.length - visibleModels.length
                      const confirming = deleting?.id === provider.id

                      return (
                        <Fragment key={provider.id}>
                          <tr className="hover:bg-foreground/[0.02]">
                            <td className={TD_CLASS}>
                              <div className="flex min-w-0 items-center gap-2">
                                <StatusDot
                                  state={provider.has_key ? "ok" : "missing"}
                                  label={provider.has_key ? "已配置密钥" : "未配置密钥"}
                                />
                                <div className="min-w-0">
                                  <p className="truncate">{provider.label}</p>
                                  <p className="truncate font-mono text-[11px] text-muted-foreground">
                                    {provider.id} · {provider.base_url}
                                  </p>
                                </div>
                              </div>
                            </td>
                            <td className={cn(TD_CLASS, "whitespace-nowrap font-mono text-[12px] text-muted-foreground")}>
                              {protocolLabel(provider.protocol)}
                            </td>
                            <td className={TD_CLASS}>
                              {provider.models.length === 0 ? (
                                <span className="text-[11px] text-muted-foreground">空目录</span>
                              ) : (
                                <div className="flex min-w-0 flex-wrap items-center gap-1">
                                  {visibleModels.map((model) => (
                                    <span
                                      key={model}
                                      title={model}
                                      className="inline-flex h-5 max-w-[12rem] items-center rounded-full bg-foreground/[0.06] px-2 font-mono text-[10px] leading-none text-muted-foreground"
                                    >
                                      <span className="min-w-0 truncate">{model}</span>
                                    </span>
                                  ))}
                                  {hiddenModels > 0 ? (
                                    <span
                                      className="inline-flex h-5 items-center rounded-full bg-foreground/[0.06] px-2 font-mono text-[10px] leading-none text-muted-foreground"
                                      title={provider.models.join("\n")}
                                    >
                                      +{formatInt(hiddenModels)}
                                    </span>
                                  ) : null}
                                </div>
                              )}
                            </td>
                            <td className={cn(TD_CLASS, "whitespace-nowrap font-mono text-[12px]")}>
                              {provider.has_key ? (
                                <span className="text-muted-foreground">{provider.key_hint}</span>
                              ) : (
                                <span className="text-red-600 dark:text-red-400">未配置</span>
                              )}
                            </td>
                            <td className={cn(TD_CLASS, "whitespace-nowrap")}>
                              {provider.balance === null ? (
                                <span className="text-[11px] text-muted-foreground">不查询</span>
                              ) : probe.phase === "failed" ? (
                                <span
                                  className="text-[11px] text-red-600 dark:text-red-400"
                                  title={probe.message}
                                >
                                  查询失败
                                </span>
                              ) : latest === null ? (
                                <span className="text-[11px] text-muted-foreground">
                                  {balancePresetLabel(provider.balance.preset)} · 未查询
                                </span>
                              ) : (
                                <span className="font-mono text-[12px] tabular-nums">
                                  {moneyText(latest.amount, latest.unit)}
                                </span>
                              )}
                            </td>
                            <td className={cn(TD_CLASS, "text-right")}>
                              <DropdownMenu>
                                <DropdownMenuTrigger asChild>
                                  <Button
                                    type="button"
                                    variant="ghost"
                                    size="icon-sm"
                                    className="text-muted-foreground"
                                    aria-label={`${provider.label} 的操作`}
                                    title="更多操作"
                                    disabled={deletingId !== null || reordering !== null}
                                  >
                                    <EllipsisIcon />
                                  </Button>
                                </DropdownMenuTrigger>
                                <DropdownMenuContent align="end" className="w-40">
                                  <DropdownMenuItem
                                    disabled={index === 0 || reordering !== null}
                                    onSelect={() => {
                                      void moveProvider(provider, -1)
                                    }}
                                  >
                                    上移
                                  </DropdownMenuItem>
                                  <DropdownMenuItem
                                    disabled={
                                      index === providers.length - 1 || reordering !== null
                                    }
                                    onSelect={() => {
                                      void moveProvider(provider, 1)
                                    }}
                                  >
                                    下移
                                  </DropdownMenuItem>
                                  <DropdownMenuSeparator />
                                  <DropdownMenuItem
                                    onSelect={() => {
                                      setWriting({ mode: "edit", provider })
                                    }}
                                  >
                                    编辑
                                  </DropdownMenuItem>
                                  {provider.balance === null ? null : (
                                    <DropdownMenuItem
                                      disabled={probe.phase === "loading"}
                                      onSelect={() => {
                                        void probeBalance(provider)
                                      }}
                                    >
                                      {probe.phase === "loading" ? "查询余额中…" : "查询余额"}
                                    </DropdownMenuItem>
                                  )}
                                  <DropdownMenuItem
                                    disabled={provider.models.length === 0}
                                    title={
                                      provider.models.length === 0
                                        ? "这家还没有模型，先补模型目录"
                                        : "会真实发送一次请求，并计入用量"
                                    }
                                    onSelect={() => {
                                      setTesting(provider)
                                    }}
                                  >
                                    测试连通性
                                  </DropdownMenuItem>
                                  <DropdownMenuSeparator />
                                  <DropdownMenuItem
                                    variant="destructive"
                                    onSelect={() => {
                                      setDeleting(provider)
                                    }}
                                  >
                                    删除
                                  </DropdownMenuItem>
                                </DropdownMenuContent>
                              </DropdownMenu>
                            </td>
                          </tr>
                          {confirming ? (
                            <tr className="bg-red-500/[0.06]">
                              <td colSpan={6} className="px-3 py-2">
                                <div className="flex flex-wrap items-center justify-end gap-2 text-[11px] leading-relaxed">
                                  <p className="mr-auto text-red-600 dark:text-red-400">
                                    删除后渠道 <span className="font-mono">{provider.id}</span>
                                    的地址、密钥和模型都会删除，无法恢复。
                                  </p>
                                  <Button
                                    type="button"
                                    variant="ghost"
                                    size="sm"
                                    className="h-7 px-2.5 text-[11px] text-muted-foreground"
                                    disabled={deletingId !== null}
                                    onClick={() => {
                                      setDeleting(null)
                                    }}
                                  >
                                    取消
                                  </Button>
                                  <Button
                                    type="button"
                                    variant="destructive"
                                    size="sm"
                                    className="h-7 px-2.5 text-[11px]"
                                    disabled={deletingId !== null}
                                    onClick={() => {
                                      void remove(provider)
                                    }}
                                  >
                                    {deletingId === provider.id ? (
                                      <LoaderCircleIcon className="animate-spin" />
                                    ) : null}
                                    确定删除
                                  </Button>
                                </div>
                              </td>
                            </tr>
                          ) : null}
                        </Fragment>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>
        </>
      )}

      {writing === null || state.phase !== "ready" ? null : (
        <Suspense fallback={null}>
          <ProviderWriteSheet
            key={writing.mode === "create" ? "create" : `edit-${writing.provider.id}`}
            mode={writing.mode}
            editing={writing.mode === "edit" ? writing.provider : undefined}
            data={state.data.providers}
            discoverSaved={discoverSaved}
            discoverDraft={discoverDraft}
            onOpenChange={(open) => {
              if (!open) {
                setWriting(null)
              }
            }}
            onSaved={() => {
              setWriting(null)
              refresh()
            }}
          />
        </Suspense>
      )}

      {testing === null ? null : (
        <Suspense fallback={null}>
          <ProviderTestSheet
            key={testing.id}
            provider={testing}
            onOpenChange={(open) => {
              if (!open) {
                setTesting(null)
              }
            }}
          />
        </Suspense>
      )}
    </div>
  )
}

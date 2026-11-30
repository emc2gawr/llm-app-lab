/**
 * 渠道页（P2：清单 + 新建 / 编辑 / 删除）。
 *
 * 画什么、按什么顺序画，仍然照设置里「模型提供商」那块的既有语言
 * （`features/settings/providers-section.tsx`）：状态点 → 名称 + id + 协议 +
 * 密钥末四位 → 模型 chip → 余额那一行。**版式抄，代码不抄**：那边是就地展开
 * 的表单，这边是抽屉。
 *
 * ## 两处交互借自 new-api（只看结构，不拷代码）
 *
 * - 页头一枚实心主按钮做「新建渠道」
 *   （`features/channels/components/channels-primary-buttons.tsx`）；
 * - 行尾一个 kebab 菜单装这家渠道的动作，删除排在最后且标红
 *   （`components/data-table-row-actions.tsx`）。
 *
 * 表单进右侧抽屉（`components/drawers/channel-mutate-drawer.tsx`），在
 * `provider-write.tsx` 里懒加载。
 *
 * ## 删除为什么用行内确认而不是弹窗
 *
 * 第一次实现用了 `ui/alert-dialog.tsx`（照 new-api 的 `ConfirmDialog`），
 * 一个组件把控制台入口 bundle 顶上去 37 kB —— 那是每个控制台用户都要下载的
 * 体积，换来的只是一个确认框。改成行内确认：点「删除」后这一行底部多出一条
 * 「取消 / 确定删除」，代价是一个 `useState`，和设置页的处理方式也一致
 * （`providers-section.tsx` 文件头第 2 条决策）。J1 要求的「二次确认」满足：
 * 第一次是菜单里的「删除」，第二次是这条确认带。
 *
 * 写操作在后端各落一条 `config.change` 审计（P2 · T1），界面不重复报账。
 */

import { lazy, Suspense, useState } from "react"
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
  ConsoleSection,
  ConsoleToolbar,
  StatPill,
  StatPillRow,
} from "@/features/console/console-blocks"
import { ConsolePage } from "@/features/console/console-page"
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
  type ProviderBalanceOverview,
  type ProviderPublic,
} from "@/lib/api"
import { formatInt, formatUnixTime } from "@/lib/format"
import { cn } from "cn"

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

/** 行里先露几个模型，其余的折成「+N」。与设置里的取值一致。 */
const VISIBLE_MODELS = 5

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

function ProviderRow({
  provider,
  overview,
  onEdit,
  onDelete,
  onTest,
  deleting,
}: {
  provider: ProviderPublic
  overview: ProviderBalanceOverview | null
  onEdit: (provider: ProviderPublic) => void
  onDelete: (provider: ProviderPublic) => Promise<void>
  onTest: (provider: ProviderPublic) => void
  /** 这一行正在被删（点过「确定删除」之后的等待）。 */
  deleting: boolean
}) {
  const [probe, setProbe] = useState<ProbeState>({ phase: "idle" })
  const [confirming, setConfirming] = useState(false)

  async function probeBalance() {
    setProbe({ phase: "loading" })
    try {
      const reading = await fetchProviderBalance(provider.id)
      if (
        reading.ok &&
        reading.amount !== undefined &&
        reading.unit !== undefined
      ) {
        setProbe({
          phase: "ready",
          amount: reading.amount,
          unit: reading.unit,
          at: reading.at,
        })
        return
      }
      setProbe({ phase: "failed", message: reading.detail ?? "没有读到余额" })
    } catch (error: unknown) {
      setProbe({ phase: "failed", message: probeMessage(error) })
    }
  }

  const visibleModels = provider.models.slice(0, VISIBLE_MODELS)
  const hiddenModels = provider.models.length - visibleModels.length

  // 三条来源的优先级：刚点的那次 > 概览里的最新样本 > 没有样本。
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

  return (
    <div className="flex min-w-0 flex-col gap-2 border-t border-border/60 px-3 py-3.5 transition-colors duration-200 first:border-t-0 hover:bg-foreground/[0.03] motion-reduce:transition-none">
      <div className="flex min-w-0 items-start gap-3">
        <span className="mt-1.5 shrink-0">
          <StatusDot
            state={provider.has_key ? "ok" : "missing"}
            label={provider.has_key ? "已配置密钥" : "未配置密钥"}
          />
        </span>

        <div className="flex min-w-0 flex-1 flex-col gap-1.5">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            <span className="text-[13px] leading-snug">{provider.label}</span>
            <span className="font-mono text-[11px] text-muted-foreground">
              {provider.id}
            </span>
            <span className="font-mono text-[11px] text-muted-foreground">
              {protocolLabel(provider.protocol)}
            </span>
            <span
              className={cn(
                "font-mono text-[11px]",
                provider.has_key
                  ? "text-muted-foreground"
                  : "text-red-600 dark:text-red-400"
              )}
              title={
                provider.has_key
                  ? "服务端只回传掩码，原密钥不会回到浏览器"
                  : "这个渠道还没有可用的密钥"
              }
            >
              {provider.has_key ? provider.key_hint : "未配置密钥"}
            </span>
          </div>

          <p className="truncate font-mono text-[11px] text-muted-foreground">
            {provider.base_url}
          </p>

          {provider.models.length > 0 ? (
            <div className="flex flex-wrap items-center gap-1">
              {visibleModels.map((model) => (
                <span
                  key={model}
                  title={model}
                  className="inline-flex h-5 max-w-[16rem] shrink-0 items-center rounded-full bg-foreground/[0.06] px-2.5 font-mono text-[11px] leading-none text-muted-foreground"
                >
                  <span className="min-w-0 truncate">{model}</span>
                </span>
              ))}
              {hiddenModels > 0 ? (
                <span className="inline-flex h-5 shrink-0 items-center rounded-full bg-foreground/[0.06] px-2 font-mono text-[11px] leading-none text-muted-foreground">
                  +{formatInt(hiddenModels)}
                </span>
              ) : null}
            </div>
          ) : (
            <p className="text-[11px] text-muted-foreground">模型目录为空</p>
          )}
        </div>

        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="shrink-0 text-muted-foreground"
              // 图标按钮没有可见文字，可访问名必须显式给。
              aria-label={`${provider.label} 的操作`}
              title="更多操作"
              disabled={deleting}
            >
              <EllipsisIcon />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-40">
            <DropdownMenuItem
              onSelect={() => {
                onEdit(provider)
              }}
            >
              编辑
            </DropdownMenuItem>
            {provider.balance === null ? null : (
              <DropdownMenuItem
                disabled={probe.phase === "loading"}
                onSelect={() => {
                  void probeBalance()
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
                  : "真调一次 /v1/chat/completions，会计入用量"
              }
              onSelect={() => {
                onTest(provider)
              }}
            >
              测试连通性
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              variant="destructive"
              onSelect={() => {
                setConfirming(true)
              }}
            >
              删除
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 pl-[calc(0.5rem+1px)] text-[11px] leading-relaxed text-muted-foreground">
        {provider.balance === null ? null : (
          <span>余额查询：{balancePresetLabel(provider.balance.preset)}</span>
        )}
        {probe.phase === "failed" ? (
          <span className="text-red-600 dark:text-red-400">{probe.message}</span>
        ) : latest === null ? (
          <span>
            {provider.balance === null
              ? "这家不查询余额"
              : "还没有余额样本：在行尾菜单里点「查询余额」读一次"}
          </span>
        ) : (
          <>
            <span className="font-mono tabular-nums text-foreground">
              {moneyText(latest.amount, latest.unit)}
            </span>
            {latest.at === undefined ? null : (
              <span>· 读于 {formatUnixTime(Math.floor(latest.at / 1000))}</span>
            )}
          </>
        )}
      </div>

      {confirming ? (
        <div className="flex min-w-0 flex-wrap items-center justify-end gap-2 rounded-lg bg-red-500/[0.06] px-3 py-2 text-[11px] leading-relaxed">
          <p className="mr-auto text-red-600 dark:text-red-400">
            删除后这家渠道的地址、密钥与模型目录都会消失，只读取不回来。
          </p>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-7 px-2.5 text-[11px] text-muted-foreground"
            disabled={deleting}
            onClick={() => {
              setConfirming(false)
            }}
          >
            取消
          </Button>
          <Button
            type="button"
            variant="destructive"
            size="sm"
            className="h-7 px-2.5 text-[11px]"
            disabled={deleting}
            onClick={() => {
              void onDelete(provider)
            }}
          >
            {deleting ? <LoaderCircleIcon className="animate-spin" /> : null}
            确定删除
          </Button>
        </div>
      ) : null}
    </div>
  )
}

export function ProvidersPage() {
  const { state, refresh, discoverSaved, discoverDraft } = useConsoleProviders()
  const [writing, setWriting] = useState<
    { mode: "create" } | { mode: "edit"; provider: ProviderPublic } | null
  >(null)
  const [deletingId, setDeletingId] = useState<string | null>(null)
  const [testing, setTesting] = useState<ProviderPublic | null>(null)

  const busy = state.phase === "loading"
  const fetchedAt = state.phase === "ready" ? state.fetchedAt : null

  const providers =
    state.phase === "ready" ? state.data.providers.providers : []
  const withBalance = providers.filter(
    (provider) => provider.balance !== null
  ).length
  const withKey = providers.filter((provider) => provider.has_key).length

  const overviewOf = (providerId: string): ProviderBalanceOverview | null => {
    if (state.phase !== "ready" || state.data.balance === null) {
      return null
    }
    return (
      state.data.balance.providers.find(
        (row) => row.provider_id === providerId
      ) ?? null
    )
  }

  async function remove(provider: ProviderPublic) {
    setDeletingId(provider.id)
    try {
      await deleteProvider(provider.id)
      toast.success(`已删除渠道 ${provider.id}`)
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
    <ConsolePage title="渠道" hint="写操作即时生效 · 删除需二次确认">
      <div className="flex flex-col gap-6">
        <ConsoleToolbar
          description="上游模型服务。密钥只写不读：服务端只回传末四位，所以这里只能告诉你「配没配」，拿不回明文。"
          busy={busy}
          onRefresh={refresh}
          fetchedAt={fetchedAt}
          actions={createButton}
        />

        {state.phase === "loading" ? (
          <StateLoading rows={3} />
        ) : state.phase === "error" ? (
          <StateError error={state.error} onRetry={refresh} />
        ) : providers.length === 0 ? (
          <div className="flex flex-col items-start gap-3">
            <p className="text-xs leading-relaxed text-muted-foreground">
              还没有配置任何渠道。没有渠道时聊天会直接返回 409（没有可用模型）。
            </p>
            {createButton}
          </div>
        ) : (
          <>
            <StatPillRow>
              <StatPill label="渠道" value={formatInt(providers.length)} />
              <StatPill label="已配置密钥" value={formatInt(withKey)} />
              <StatPill label="可查余额" value={formatInt(withBalance)} />
            </StatPillRow>
            <ConsoleSection
              title="渠道清单"
              hint="写操作会落一条 config.change 审计；余额要点菜单里的「查询余额」才去问一次上游"
              divided={false}
            >
              <div className="flex min-w-0 flex-col overflow-hidden rounded-xl border border-border/60">
                {providers.map((provider) => (
                  <ProviderRow
                    key={provider.id}
                    provider={provider}
                    overview={overviewOf(provider.id)}
                    deleting={deletingId === provider.id}
                    onEdit={(target) => {
                      setWriting({ mode: "edit", provider: target })
                    }}
                    onDelete={remove}
                    onTest={(target) => {
                      setTesting(target)
                    }}
                  />
                ))}
              </div>
            </ConsoleSection>
          </>
        )}
      </div>

      {writing === null || state.phase !== "ready" ? null : (
        <Suspense fallback={null}>
          <ProviderWriteSheet
            key={
              writing.mode === "create"
                ? "create"
                : `edit-${writing.provider.id}`
            }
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
    </ConsolePage>
  )
}

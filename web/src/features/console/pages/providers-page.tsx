/**
 * 渠道页（P1，只读）。
 *
 * 画什么、按什么顺序画，都是照设置里「模型提供商」那块的既有语言来的
 * （`features/settings/providers-section.tsx`）：状态点 → 名称 + id + 协议 +
 * 密钥末四位 → 模型 chip → 余额那一行。**故意不 import 那个组件**：
 * 它是写入口（编辑 / 删除 / 表单 / 发现模型），带着整张表单的状态；
 * 这一页只读，共用组件就得给每个写操作加 `disabled` 分支，改一处牵两处。
 * 抄的是版式，不是代码。
 *
 * 唯一的「动作」是「查询余额」—— 它是 `GET /admin/providers/{id}/balance`，
 * 只读，不改变任何服务端状态（会去问一次上游账单接口，所以仍然是点一下才发，
 * 不在页面打开时打 N 个外部请求）。
 */

import { useState } from "react"
import { RefreshCwIcon } from "lucide-react"

import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import { ConsolePage } from "@/features/console/console-page"
import { useConsoleProviders } from "@/features/console/use-console-providers"
import { StatusDot } from "@/features/settings/settings-chrome"
import {
  ApiError,
  fetchProviderBalance,
  type ProviderBalanceOverview,
  type ProviderPublic,
} from "@/lib/api"
import { formatInt, formatUnixTime } from "@/lib/format"
import { cn } from "cn"

/** 行里先露几个模型，其余的折成「+N」。与设置里的取值一致。 */
const VISIBLE_MODELS = 5

const PROTOCOL_LABELS: Record<string, string> = {
  "openai-chat": "OpenAI 兼容",
  "anthropic-messages": "Anthropic Messages",
}

const BALANCE_PRESET_LABELS: Record<string, string> = {
  "openai-billing": "one-api 类中转站",
  deepseek: "DeepSeek 官方",
  custom: "自定义接口",
}

function moneyText(amount: number, unit: string): string {
  return `${unit === "cny" ? "¥" : "$"}${amount.toFixed(2)}`
}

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
}: {
  provider: ProviderPublic
  overview: ProviderBalanceOverview | null
}) {
  const [probe, setProbe] = useState<ProbeState>({ phase: "idle" })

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
    <div className="flex min-w-0 flex-col gap-2 rounded-xl px-3 py-3 transition-colors duration-200 hover:bg-foreground/[0.03] motion-reduce:transition-none">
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
              {PROTOCOL_LABELS[provider.protocol] ?? provider.protocol}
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
                  className="inline-flex h-5 max-w-[14rem] shrink-0 items-center truncate rounded-full bg-foreground/[0.06] px-2 font-mono text-[11px] leading-none text-muted-foreground"
                >
                  {model}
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

        {provider.balance === null ? null : (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={probeBalance}
            disabled={probe.phase === "loading"}
            className="h-7 shrink-0 px-2.5 text-[11px]"
          >
            {probe.phase === "loading" ? "查询中…" : "查询余额"}
          </Button>
        )}
      </div>

      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 pl-[calc(0.5rem+1px)] text-[11px] leading-relaxed text-muted-foreground">
        {provider.balance === null ? null : (
          <span>
            余额查询：
            {BALANCE_PRESET_LABELS[provider.balance.preset] ??
              provider.balance.preset}
          </span>
        )}
        {probe.phase === "failed" ? (
          <span className="text-red-600 dark:text-red-400">
            {probe.message}
          </span>
        ) : latest === null ? (
          <span>
            {provider.balance === null
              ? "这家不查询余额"
              : "还没有余额样本：点「查询余额」读一次"}
          </span>
        ) : (
          <>
            <span className="font-mono tabular-nums text-foreground">
              {moneyText(latest.amount, latest.unit)}
            </span>
            {latest.at === undefined ? null : (
              <span>
                · 读于{" "}
                {formatUnixTime(Math.floor(latest.at / 1000))}
              </span>
            )}
          </>
        )}
      </div>
    </div>
  )
}

export function ProvidersPage() {
  const { state, refresh } = useConsoleProviders()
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

  return (
    <ConsolePage title="渠道" hint="只读 · 写操作在 P2">
      <div className="flex flex-col gap-6">
        <div className="flex items-start justify-between gap-4">
          <p className="min-w-0 text-xs leading-relaxed text-muted-foreground">
            上游模型服务。密钥只写不读：服务端只回传末四位，
            所以这一页能告诉你「配没配」，拿不回明文。
          </p>
          <div className="flex shrink-0 flex-col items-end gap-1">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={refresh}
              disabled={busy}
              className="h-7 px-2.5 text-[11px]"
            >
              <RefreshCwIcon className="size-3.5" aria-hidden="true" />
              刷新
            </Button>
            <p className="font-mono text-[11px] tabular-nums text-muted-foreground/60">
              {fetchedAt === null
                ? "尚未更新"
                : `更新于 ${formatUnixTime(Math.floor(fetchedAt / 1000))}`}
            </p>
          </div>
        </div>

        {state.phase === "loading" ? (
          <StateLoading rows={3} />
        ) : state.phase === "error" ? (
          <StateError error={state.error} onRetry={refresh} />
        ) : providers.length === 0 ? (
          <p className="text-xs leading-relaxed text-muted-foreground">
            还没有配置任何渠道。P2 会在这里加新建入口；在那之前只能用
            <span className="font-mono"> data/providers.json </span>
            或设置 → 模型提供商。
          </p>
        ) : (
          <>
            <p className="text-[11px] tabular-nums text-muted-foreground">
              {formatInt(providers.length)} 个渠道 · {formatInt(withKey)} 个已配置密钥
              {withBalance > 0 ? ` · ${formatInt(withBalance)} 个可查余额` : null}
            </p>
            <div className="-mx-3 flex min-w-0 flex-col gap-1">
              {providers.map((provider) => (
                <ProviderRow
                  key={provider.id}
                  provider={provider}
                  overview={overviewOf(provider.id)}
                />
              ))}
            </div>
          </>
        )}
      </div>
    </ConsolePage>
  )
}

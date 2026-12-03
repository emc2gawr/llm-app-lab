/** 「模型提供商」页：密钥只写不读（服务端只回 `key_hint`），编辑态密钥框初始为空、留空提交 = 不改；模型发现两段式，候选只进草稿。 */

import { useState } from "react"
import { LoaderCircleIcon, PlusIcon } from "lucide-react"
import { toast } from "sonner"

import { field } from "@/components/assistant-ui/elements/surfaces"
import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import { FieldGroup } from "@/components/ui/field"
import { BalanceFields } from "@/features/provider-form/balance-fields"
import { Chip } from "@/features/provider-form/chip"
import { ProviderIdentityFields } from "@/features/provider-form/fields"
import { balancePresetLabel, moneyText } from "@/features/provider-form/labels"
import { ModelsField } from "@/features/provider-form/models-field"
import {
  useProviderForm,
  type DiscoverDraft,
  type DiscoverSaved,
} from "@/features/provider-form/use-provider-form"
import { messageOf } from "@/features/provider-form/utils"
import {
  SettingsNote,
  SettingsPageHeader,
  SettingsStack,
  StatusDot,
} from "@/features/settings/settings-chrome"
import { useProviders } from "@/features/settings/use-providers"
import {
  deleteProvider,
  fetchProviderBalance,
  type ProviderListResponse,
  type ProviderPublic,
} from "@/lib/api"
import { useAppState } from "@/lib/app-state"
import { cn } from "cn"

/** 行里先露几个模型 chip，其余的折成「+N」。 */
const VISIBLE_MODELS = 6

/** 一次「查余额」的结果。只在行内显示，不缓存也不上报。 */
type BalanceProbe =
  | { phase: "idle" }
  | { phase: "loading" }
  | { phase: "ready"; amount: number; unit: string }
  | { phase: "failed"; message: string }

export function ProvidersSection() {
  const { state, refresh, discoverSaved, discoverDraft } = useProviders()
  const { openSettings } = useAppState()

  const [creating, setCreating] = useState(false)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  const header = (
    <SettingsPageHeader title="模型提供商" />
  )

  if (state.phase === "loading") {
    return (
      <div className="flex min-w-0 flex-col gap-6">
        {header}
        <StateLoading rows={3} />
      </div>
    )
  }

  if (state.phase === "error") {
    return (
      <div className="flex min-w-0 flex-col gap-6">
        {header}
        <StateError
          error={state.error}
          onRetry={refresh}
          onOpenToken={() => {
            openSettings("token")
          }}
        />
      </div>
    )
  }

  const { data } = state
  const editing = editingId
    ? (data.providers.find((item) => item.id === editingId) ?? null)
    : null

  function closeForm() {
    setCreating(false)
    setEditingId(null)
  }

  async function handleDelete(provider: ProviderPublic) {
    setBusyId(provider.id)
    setActionError(null)
    try {
      await deleteProvider(provider.id)
      if (editingId === provider.id) {
        setEditingId(null)
      }
      toast.success(`已删除 ${provider.label}`)
      refresh()
    } catch (error: unknown) {
      setActionError(messageOf(error))
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="flex min-w-0 flex-col">
      <SettingsStack>
        {header}

        {actionError ? (
          <SettingsNote tone="warning">{actionError}</SettingsNote>
        ) : null}

        <div className="flex min-w-0 flex-col gap-2">
          <div className="divide-y divide-border/60 border-t border-border/60">
            {data.providers.map((provider) =>
              editing?.id === provider.id ? (
                <ProviderForm
                  key={`edit-${provider.id}`}
                  mode="edit"
                  editing={provider}
                  data={data}
                  discoverSaved={discoverSaved}
                  discoverDraft={discoverDraft}
                  onClose={closeForm}
                  onSaved={() => {
                    closeForm()
                    refresh()
                  }}
                />
              ) : (
                <ProviderRow
                  key={provider.id}
                  provider={provider}
                  busy={busyId === provider.id}
                  onEdit={() => {
                    setCreating(false)
                    setEditingId(provider.id)
                  }}
                  onDelete={() => void handleDelete(provider)}
                />
              )
            )}
          </div>

          {creating ? (
            <ProviderForm
              key="create"
              mode="create"
              data={data}
              discoverSaved={discoverSaved}
              discoverDraft={discoverDraft}
              onClose={closeForm}
              onSaved={() => {
                closeForm()
                refresh()
              }}
            />
          ) : (
            <button
              type="button"
              onClick={() => {
                setEditingId(null)
                setCreating(true)
              }}
              className="flex h-10 w-full items-center justify-center gap-1.5 rounded-2xl border border-dashed border-border/60 text-[13px] text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.03] hover:text-foreground motion-reduce:transition-none"
            >
              <PlusIcon className="size-3.5" />
              添加模型提供商
            </button>
          )}
        </div>
      </SettingsStack>
    </div>
  )
}

function ProviderRow({
  provider,
  busy,
  onEdit,
  onDelete,
}: {
  provider: ProviderPublic
  busy: boolean
  onEdit: () => void
  onDelete: () => void
}) {
  const [confirming, setConfirming] = useState(false)
  const [expanded, setExpanded] = useState(false)
  // 余额是「点一下才查」的：页面打开时不打 N 个外部账单接口。
  const [balance, setBalance] = useState<BalanceProbe>({ phase: "idle" })

  async function probeBalance() {
    setBalance({ phase: "loading" })
    try {
      const reading = await fetchProviderBalance(provider.id)
      if (
        reading.ok &&
        reading.amount !== undefined &&
        reading.unit !== undefined
      ) {
        setBalance({ phase: "ready", amount: reading.amount, unit: reading.unit })
        return
      }
      setBalance({ phase: "failed", message: reading.detail ?? "没有读到余额" })
    } catch (error: unknown) {
      setBalance({ phase: "failed", message: messageOf(error) })
    }
  }

  const visible = expanded
    ? provider.models
    : provider.models.slice(0, VISIBLE_MODELS)
  const hidden = provider.models.length - visible.length
  // 显示名与 id 相同时不再重复一行，把宽度让给模型 chip。
  const showId = provider.id !== provider.label.toLowerCase()
  // 占位密钥的掩码是「—」，没有信息量；未配置时由上面的红色徽标说明。
  const showKey = provider.has_key && provider.key_hint.length > 1
  const metaVisible =
    showKey || showId || balance.phase === "ready" || balance.phase === "failed"

  return (
    <div className="flex min-w-0 gap-3 py-3.5 transition-colors duration-200 hover:bg-foreground/[0.03] motion-reduce:transition-none">
      <span className="mt-[5px] shrink-0">
        <StatusDot
          state={provider.has_key ? "ok" : "missing"}
          label={provider.has_key ? "已配置密钥" : "未配置密钥"}
        />
      </span>

      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <span className="text-[13px] leading-snug">{provider.label}</span>
          <Chip className="font-mono text-[10px] tracking-wide">
            {provider.protocol}
          </Chip>
          {provider.has_key ? null : <Chip tone="danger">未配置密钥</Chip>}

          <div className="ml-auto flex shrink-0 items-center gap-0.5">
            {confirming ? (
              <>
                <Button
                  type="button"
                  size="xs"
                  disabled={busy}
                  className="bg-red-500/[0.08] text-red-600 hover:bg-red-500/[0.14] dark:text-red-400"
                  onClick={onDelete}
                >
                  {busy ? <LoaderCircleIcon className="animate-spin" /> : null}
                  确定删除
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  disabled={busy}
                  className="text-muted-foreground"
                  onClick={() => {
                    setConfirming(false)
                  }}
                >
                  取消
                </Button>
              </>
            ) : (
              <>
                {provider.balance ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="h-7 px-2 text-[11px] text-muted-foreground"
                    disabled={balance.phase === "loading"}
                    title={`余额查询：${balancePresetLabel(provider.balance.preset)}`}
                    onClick={() => void probeBalance()}
                  >
                    {balance.phase === "loading" ? (
                      <LoaderCircleIcon className="animate-spin" />
                    ) : null}
                    余额
                  </Button>
                ) : null}
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="h-7 px-2 text-[11px] text-muted-foreground"
                  onClick={onEdit}
                >
                  编辑
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="h-7 px-2 text-[11px] text-muted-foreground"
                  onClick={() => {
                    setConfirming(true)
                  }}
                >
                  删除
                </Button>
              </>
            )}
          </div>
        </div>

        {metaVisible ? (
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-[11px] leading-relaxed text-muted-foreground">
            {showKey ? (
              <span
                className="font-mono"
                title="服务端只回传掩码，原密钥不会回到浏览器"
              >
                密钥 {provider.key_hint}
              </span>
            ) : null}
          {showId ? (
            <>
              <span aria-hidden className="text-muted-foreground/40">
                ·
              </span>
              <span className="font-mono">{provider.id}</span>
            </>
          ) : null}
          {balance.phase === "ready" ? (
            <>
              <span aria-hidden className="text-muted-foreground/40">
                ·
              </span>
              <span className="font-mono tabular-nums text-foreground">
                余额 {moneyText(balance.amount, balance.unit)}
              </span>
            </>
          ) : null}
          {balance.phase === "failed" ? (
            <>
              <span aria-hidden className="text-muted-foreground/40">
                ·
              </span>
              <span className="text-red-600 dark:text-red-400">
                {balance.message}
              </span>
            </>
          ) : null}
          </div>
        ) : null}

        {provider.models.length > 0 ? (
          <div className="flex flex-wrap items-center gap-1">
            {visible.map((model) => (
              <Chip key={model} title={model} className="font-mono">
                {model}
              </Chip>
            ))}
            {hidden > 0 ? (
              <button
                type="button"
                onClick={() => {
                  setExpanded(true)
                }}
                className="inline-flex h-5 items-center rounded-full bg-foreground/[0.06] px-2 font-mono text-[11px] leading-none text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.10] hover:text-foreground motion-reduce:transition-none"
              >
                +{hidden}
              </button>
            ) : expanded && provider.models.length > VISIBLE_MODELS ? (
              <button
                type="button"
                onClick={() => {
                  setExpanded(false)
                }}
                className="inline-flex h-5 items-center rounded-full px-2 text-[11px] leading-none text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.04] hover:text-foreground motion-reduce:transition-none"
              >
                收起
              </button>
            ) : null}
          </div>
        ) : (
          <p className="text-[11px] leading-relaxed text-muted-foreground">
            模型目录为空
          </p>
        )}
      </div>
    </div>
  )
}

function ProviderForm({
  mode,
  editing,
  data,
  discoverSaved,
  discoverDraft,
  onClose,
  onSaved,
}: {
  mode: "create" | "edit"
  editing?: ProviderPublic
  data: ProviderListResponse
  discoverSaved: DiscoverSaved
  discoverDraft: DiscoverDraft
  onClose: () => void
  onSaved: () => void
}) {
  // 状态、派生量与提交规则都在共享层；这里只决定「字段怎么排」。
  const form = useProviderForm({
    mode,
    editing,
    data,
    discoverSaved,
    discoverDraft,
    onSaved,
  })

  return (
    <div
      className={cn(
        field,
        "flex min-w-0 flex-col rounded-xl p-3.5 transition-colors duration-200 motion-reduce:transition-none"
      )}
    >
      <FieldGroup className="gap-4">
        <ProviderIdentityFields form={form} />
        <ModelsField form={form}>
          {/* 余额折叠块原先就长在「模型目录」块里，保持 DOM 位置不变。 */}
          <BalanceFields form={form} />
        </ModelsField>
      </FieldGroup>

      {form.saveError ? (
        <div className="mt-3">
          <SettingsNote tone="warning">{form.saveError}</SettingsNote>
        </div>
      ) : null}

      <div className="mt-3 flex items-center justify-end gap-2 border-t border-border/60 pt-3">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="text-muted-foreground"
          disabled={form.saving}
          onClick={onClose}
        >
          取消
        </Button>
        <Button
          type="button"
          size="sm"
          className="bg-foreground text-background hover:bg-foreground/90"
          disabled={!form.canSave}
          onClick={() => void form.handleSave()}
        >
          {form.saving ? <LoaderCircleIcon className="animate-spin" /> : null}
          {form.creating ? "创建提供商" : "保存"}
        </Button>
      </div>
    </div>
  )
}

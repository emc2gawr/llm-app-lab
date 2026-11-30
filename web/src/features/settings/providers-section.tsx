/**
 * 设置弹窗里「模型提供商」页。
 *
 * ## 三条不该被"顺手优化"掉的决策
 *
 * 1. **密钥只写不读。** 服务端永远不会把 `api_key` 回传给浏览器（只回
 *    `key_hint` 掩码）。所以编辑态的这个输入框**初始为空**，placeholder 里
 *    写着「已保存 sk-…a1b2，留空则不改」，留空提交等于"不改密钥"。任何"帮
 *    用户回填"的尝试都只能是假装 —— 前端根本拿不到原值。
 *
 * 2. **删除用行内二次确认，不用弹窗。** 本仓没有通用的 `dialog.tsx`，只有给
 *    文档删除用的 AlertDialog（语义不同，那是不可恢复的正文删除）。而原生
 *    `window.confirm` 在深色主题里是一个白底系统框，突然糊脸。行内把两个按钮
 *    换成「确定删除 / 取消」，代价是一个 `useState`。
 *
 * 3. **`Chip` 是本地组件，不用 shadcn 的 `Badge`。** Badge 的 `secondary` /
 *    `outline` 会引入第三种底色和第二条边线，和这里「一层纸 + 两档表面」的
 *    规则打架。这里的 chip 只有 `bg-foreground/[0.06]` 一档。
 *
 * ## 表单就地展开，不跳页
 *
 * 点「添加」或某一行的「编辑」，表单就在列表里展开（编辑时替换那一行）。模型
 * 目录走 DSH 的两段式：**「获取可用模型」只把候选放进草稿，点「更新列表」才
 * 写进要提交的 `models`** —— 上游一次返回几十个模型，误点一下就把列表覆盖掉
 * 是不可接受的。
 *
 * 新增时服务端还没有这个 provider，所以发现请求用 `discoverDraft`：把表单里
 * 填的 `base_url` / `protocol` / `api_key` 直接发过去问，密钥不落盘。
 */

import { useState, type ReactNode } from "react"
import {
  ChevronRightIcon,
  DownloadIcon,
  EyeIcon,
  EyeOffIcon,
  LoaderCircleIcon,
  PlusIcon,
} from "lucide-react"
import { toast } from "sonner"

import { collapsePanel, field } from "@/components/assistant-ui/elements/surfaces"
import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import {
  Field,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Textarea } from "@/components/ui/textarea"
import {
  SettingsNote,
  SettingsPageHeader,
  SettingsStack,
  StatusDot,
} from "@/features/settings/settings-chrome"
import { useProviders } from "@/features/settings/use-providers"
import {
  ApiError,
  createProvider,
  deleteProvider,
  fetchProviderBalance,
  updateProvider,
  type BalanceConfigPublic,
  type ProviderListResponse,
  type ProviderPublic,
} from "@/lib/api"
import { useAppState } from "@/lib/app-state"
import { cn } from "cn"

/** 行里先露几个模型 chip，其余的折成「+N」。 */
const VISIBLE_MODELS = 6
/** 与后端 `store.py` 的 id 规则一致：小写字母开头，最长 32 位。 */
const PROVIDER_ID_PATTERN = /^[a-z][a-z0-9-]{0,31}$/
const formLabel = "text-foreground/80"

/** 本地状态标签。不用 shadcn Badge，理由见文件头第 3 条。 */
function Chip({
  tone = "neutral",
  className,
  title,
  children,
}: {
  tone?: "neutral" | "success" | "danger"
  className?: string
  title?: string
  children: ReactNode
}) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex h-5 shrink-0 items-center gap-1 rounded-full px-2 text-[11px] leading-none font-medium",
        tone === "neutral" && "bg-foreground/[0.06] text-muted-foreground",
        tone === "success" && "bg-emerald-500/[0.08] text-emerald-500",
        tone === "danger" &&
          "bg-red-500/[0.06] text-red-600 dark:text-red-400",
        className
      )}
    >
      {children}
    </span>
  )
}

/** 一次「获取可用模型」的结果 —— 只对这一次点击有意义，所以由表单自己持。 */
type Discovery =
  | { phase: "idle" }
  | { phase: "loading" }
  | { phase: "ready"; models: string[] }
  | { phase: "failed"; message: string }

/** 一次「查余额」的结果。只在行内显示，不缓存也不上报。 */
type BalanceProbe =
  | { phase: "idle" }
  | { phase: "loading" }
  | { phase: "ready"; amount: number; unit: string }
  | { phase: "failed"; message: string }

/** 422 时 `detail` 是后端给的人话（哪个字段、什么规则），比 message 有用。 */
function messageOf(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 422 && typeof error.detail === "string") {
      return error.detail
    }
    return error.displayMessage
  }
  return "无法连接到后端服务"
}

/** 换行分隔的手填 ID → 数组。去空行、去重、保持顺序。 */
function parseManualIds(raw: string): string[] {
  const seen = new Set<string>()
  for (const line of raw.split("\n")) {
    const value = line.trim()
    if (value !== "") {
      seen.add(value)
    }
  }
  return [...seen]
}

/** 合并两组模型 ID：保留先出现的顺序，去重。 */
function mergeModels(current: string[], extra: string[]): string[] {
  const merged = [...current]
  const seen = new Set(current)
  for (const model of extra) {
    if (!seen.has(model)) {
      seen.add(model)
      merged.push(model)
    }
  }
  return merged
}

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

/** 协议的展示名：技术 id 仍写进请求，界面给人看的是这行字。 */
const PROTOCOL_OPENAI_CHAT = "openai-chat"
const PROTOCOL_ANTHROPIC = "anthropic-messages"

const PROTOCOL_LABELS: Record<string, string> = {
  [PROTOCOL_OPENAI_CHAT]: "OpenAI 兼容",
  [PROTOCOL_ANTHROPIC]: "Anthropic Messages",
}

function protocolLabel(protocol: string): string {
  return PROTOCOL_LABELS[protocol] ?? protocol
}

const BALANCE_PRESET_LABELS: Record<string, string> = {
  "openai-billing": "one-api 类中转站",
  deepseek: "DeepSeek 官方",
  custom: "自定义接口",
}

function balancePresetLabel(preset: string): string {
  return BALANCE_PRESET_LABELS[preset] ?? preset
}

/** `87.5` + `usd` → `$87.50`。不换算汇率，只标单位。 */
function moneyText(amount: number, unit: string): string {
  return `${unit === "cny" ? "¥" : "$"}${amount.toFixed(2)}`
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

  return (
    <div className="flex min-w-0 items-start gap-3 py-3 transition-colors duration-200 hover:bg-foreground/[0.03] motion-reduce:transition-none">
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
            {provider.protocol}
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
                : "这个提供商还没有可用的密钥"
            }
          >
            {provider.has_key ? provider.key_hint : "未配置密钥"}
          </span>
        </div>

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

        {provider.balance ? (
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] leading-relaxed text-muted-foreground">
            <span>余额查询：{balancePresetLabel(provider.balance.preset)}</span>
            {balance.phase === "ready" ? (
              <span className="font-mono tabular-nums text-foreground">
                {moneyText(balance.amount, balance.unit)}
              </span>
            ) : null}
            {balance.phase === "failed" ? (
              <span className="text-red-600 dark:text-red-400">
                {balance.message}
              </span>
            ) : null}
          </div>
        ) : null}
      </div>

      <div className="flex shrink-0 items-center gap-1">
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
  discoverSaved: (providerId: string) => Promise<{
    models: string[]
    error: string | null
  }>
  discoverDraft: (input: {
    base_url: string
    protocol: string
    api_key?: string
  }) => Promise<{ models: string[]; error: string | null }>
  onClose: () => void
  onSaved: () => void
}) {
  const creating = mode === "create"

  const [id, setId] = useState(editing?.id ?? "")
  const [label, setLabel] = useState(editing?.label ?? "")
  const [baseUrl, setBaseUrl] = useState(editing?.base_url ?? "")
  // 默认协议固定成最常见的 `openai-chat`：`data.protocols` 是按 id 排序的，
  // 直接取第一个会让「添加」表单默认停在 Anthropic 上（字母序在前）。
  const [protocol, setProtocol] = useState(
    editing?.protocol ??
      (data.protocols.includes(PROTOCOL_OPENAI_CHAT)
        ? PROTOCOL_OPENAI_CHAT
        : (data.protocols[0] ?? PROTOCOL_OPENAI_CHAT))
  )
  // 密钥只写不读：编辑态初始为空，留空提交 = 不改。
  const [apiKey, setApiKey] = useState("")
  const [revealKey, setRevealKey] = useState(false)
  const [models, setModels] = useState<string[]>(editing?.models ?? [])
  const [manualText, setManualText] = useState("")
  const [manualOpen, setManualOpen] = useState(false)

  // 余额查询（可选）：默认收起。`balanceOn=false` 时提交 `null` ——
  // 对后端来说「null = 关掉」，对用户来说就是「我不需要这个功能」。
  const [balanceOpen, setBalanceOpen] = useState(false)
  const [balanceOn, setBalanceOn] = useState(editing?.balance != null)
  const [balancePreset, setBalancePreset] = useState(
    editing?.balance?.preset ?? "openai-billing"
  )
  const [balanceUnit, setBalanceUnit] = useState(editing?.balance?.unit ?? "usd")
  const [balanceUrl, setBalanceUrl] = useState(editing?.balance?.url ?? "")
  const [balancePath, setBalancePath] = useState(editing?.balance?.path ?? "")
  const [balancePerUnit, setBalancePerUnit] = useState(
    String(editing?.balance?.per_unit ?? 1)
  )

  const [discovery, setDiscovery] = useState<Discovery>({ phase: "idle" })
  const [picked, setPicked] = useState<string[]>([])
  const [filter, setFilter] = useState("")

  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)

  const trimmedId = id.trim()
  const trimmedBaseUrl = baseUrl.trim()
  const manualIds = parseManualIds(manualText)
  const mergedModels = mergeModels(models, manualIds)

  const idMalformed = creating && trimmedId !== "" && !PROVIDER_ID_PATTERN.test(trimmedId)
  const idTaken =
    creating &&
    (data.reserved_ids.includes(trimmedId) ||
      data.providers.some((item) => item.id === trimmedId))
  const tooManyModels = mergedModels.length > data.max_models
  const canSave =
    trimmedBaseUrl !== "" &&
    (!creating || (trimmedId !== "" && !idMalformed && !idTaken)) &&
    !tooManyModels &&
    !saving

  const discovered = discovery.phase === "ready" ? discovery.models : []
  const filtered = discovered.filter((model) => {
    const keyword = filter.trim().toLowerCase()
    return keyword === "" || model.toLowerCase().includes(keyword)
  })

  async function handleDiscover() {
    if (trimmedBaseUrl === "") {
      return
    }
    setDiscovery({ phase: "loading" })
    setSaveError(null)
    try {
      const result = creating
        ? await discoverDraft({
            base_url: trimmedBaseUrl,
            protocol,
            // 空密钥不发这个字段：本地 LM Studio 不需要鉴权。
            api_key: apiKey.trim() === "" ? undefined : apiKey.trim(),
          })
        : // 编辑态用服务端存着的密钥，密钥不出服务端。
          await discoverSaved(editing?.id ?? "")
      if (result.error) {
        setDiscovery({ phase: "failed", message: result.error })
        return
      }
      if (result.models.length === 0) {
        setDiscovery({ phase: "failed", message: "上游没有返回任何模型" })
        return
      }
      setDiscovery({ phase: "ready", models: result.models })
      setPicked(result.models)
      setFilter("")
    } catch (error: unknown) {
      setDiscovery({ phase: "failed", message: messageOf(error) })
    }
  }

  function togglePicked(model: string) {
    setPicked((current) =>
      current.includes(model)
        ? current.filter((item) => item !== model)
        : [...current, model]
    )
  }

  /** 两段式的第二段：把勾选的候选**合并**进要提交的列表。 */
  function handleApplyDiscovery() {
    const next = mergeModels(models, picked)
    const added = next.length - models.length
    setModels(next)
    setDiscovery({ phase: "idle" })
    setPicked([])
    if (added > 0) {
      toast.success(`已加入 ${added} 个模型`)
    }
  }

  /** 表单 → 请求体。关闭时必须是 `null`（PATCH 语义：null = 关掉）。 */
  function balancePayload(): BalanceConfigPublic | null {
    if (!balanceOn) {
      return null
    }
    const perUnit = Number(balancePerUnit)
    return {
      preset: balancePreset,
      unit: balanceUnit,
      url: balanceUrl.trim(),
      path: balancePath.trim(),
      per_unit: Number.isFinite(perUnit) && perUnit > 0 ? perUnit : 1,
    }
  }

  async function handleSave() {
    if (!canSave) {
      return
    }
    setSaving(true)
    setSaveError(null)
    try {
      if (creating) {
        await createProvider({
          id: trimmedId,
          label: label.trim() === "" ? trimmedId : label.trim(),
          base_url: trimmedBaseUrl,
          protocol,
          api_key: apiKey.trim(),
          models: mergedModels,
          balance: balancePayload(),
        })
        toast.success("已创建提供商")
      } else if (editing) {
        const patch: {
          label?: string
          base_url?: string
          protocol?: string
          models?: string[]
          api_key?: string
          balance?: BalanceConfigPublic | null
        } = {
          label: label.trim() === "" ? editing.label : label.trim(),
          base_url: trimmedBaseUrl,
          protocol,
          models: mergedModels,
          balance: balancePayload(),
        }
        // 留空 = 不改密钥。空串不是"清空密钥"（后端也没有这个语义）。
        if (apiKey.trim() !== "") {
          patch.api_key = apiKey.trim()
        }
        await updateProvider(editing.id, patch)
        toast.success("已保存")
      }
      onSaved()
    } catch (error: unknown) {
      setSaveError(messageOf(error))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div
      className={cn(
        field,
        "flex min-w-0 flex-col rounded-xl p-3.5 transition-colors duration-200 motion-reduce:transition-none"
      )}
    >
      <FieldGroup className="gap-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field className="gap-1.5">
            <FieldLabel htmlFor="provider-id" className={formLabel}>
              Provider ID
            </FieldLabel>
            <Input
              id="provider-id"
              value={id}
              onChange={(event) => {
                setId(event.target.value)
              }}
              disabled={!creating}
              autoComplete="off"
              spellCheck={false}
              placeholder="acme"
              className="font-mono text-[13px]"
            />
            <FieldDescription>
               小写字母开头，最长 32 位，创建后不能改。
            </FieldDescription>
            {idMalformed ? (
              <FieldError>
                ID 只能用小写字母、数字和连字符，且必须以字母开头。
              </FieldError>
            ) : idTaken ? (
              <FieldError>
                {data.reserved_ids.includes(trimmedId)
                  ? "这是内置 ID，不能复用。"
                  : "已经有同名提供商了。"}
              </FieldError>
            ) : null}
          </Field>

          <Field className="gap-1.5">
            <FieldLabel htmlFor="provider-label" className={formLabel}>
              显示名称
            </FieldLabel>
            <Input
              id="provider-label"
              value={label}
              onChange={(event) => {
                setLabel(event.target.value)
              }}
              autoComplete="off"
              placeholder="Acme Claude"
            />
          </Field>
        </div>

        <Field className="gap-1.5">
          <FieldLabel htmlFor="provider-base-url" className={formLabel}>
            API 地址
          </FieldLabel>
          <Input
            id="provider-base-url"
            value={baseUrl}
            onChange={(event) => {
              setBaseUrl(event.target.value)
            }}
            autoComplete="off"
            spellCheck={false}
            placeholder={
              protocol === PROTOCOL_ANTHROPIC
                ? "https://api.anthropic.com"
                : "https://api.deepseek.com/v1"
            }
            className="font-mono text-[13px]"
          />
          <FieldDescription>
            {protocol === PROTOCOL_ANTHROPIC ? (
              <>
                填到域名或 <code className="font-mono">/v1</code> 为止，不要带
                <code className="font-mono">/v1/messages</code>。
              </>
            ) : (
              <>
                到 <code className="font-mono">/v1</code> 为止，不要带
                <code className="font-mono">/chat/completions</code>。
              </>
            )}
          </FieldDescription>
        </Field>

        <Field className="gap-1.5">
          <FieldLabel htmlFor="provider-protocol" className={formLabel}>
            API 协议
          </FieldLabel>
          <Select
            value={protocol}
            onValueChange={(next) => {
              setProtocol(next)
            }}
          >
            <SelectTrigger
              id="provider-protocol"
              className="w-full text-[13px]"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {data.protocols.map((item) => (
                <SelectItem key={item} value={item}>
                  {protocolLabel(item)}（{item}）
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>

        <Field className="gap-1.5">
          <FieldLabel htmlFor="provider-api-key" className={formLabel}>
            API 密钥
          </FieldLabel>
          <div className="relative">
            <Input
              id="provider-api-key"
              value={apiKey}
              onChange={(event) => {
                setApiKey(event.target.value)
              }}
              // type 保持 text，用 -webkit-text-security 遮住：
              // 密码框会招来浏览器密码管理器的自动填充，把 API 密钥当登录密码存。
              type="text"
              autoComplete="off"
              spellCheck={false}
              placeholder={
                editing?.has_key
                  ? `已保存 ${editing.key_hint}，留空则不改`
                  : "粘贴该服务的 API 密钥"
              }
              className={cn(
                "pr-9 font-mono text-[13px]",
                !revealKey && "[-webkit-text-security:disc]"
              )}
            />
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              aria-label={revealKey ? "隐藏密钥" : "显示密钥"}
              className="absolute top-1/2 right-1 -translate-y-1/2 text-muted-foreground"
              onClick={() => {
                setRevealKey((current) => !current)
              }}
            >
              {revealKey ? <EyeOffIcon /> : <EyeIcon />}
            </Button>
          </div>
          <FieldDescription>只写不读，保存后只回显掩码。</FieldDescription>
        </Field>

        <div className="flex min-w-0 flex-col gap-2 border-t border-border/60 pt-3">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0">
              <p className="text-[13px] leading-snug">模型目录</p>
            </div>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="shrink-0 px-2 text-[11px] text-muted-foreground"
              disabled={trimmedBaseUrl === "" || discovery.phase === "loading"}
              onClick={() => void handleDiscover()}
            >
              {discovery.phase === "loading" ? (
                <LoaderCircleIcon className="animate-spin" />
              ) : (
                <DownloadIcon />
              )}
              获取可用模型
            </Button>
          </div>

          {discovery.phase === "loading" ? (
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              正在向上游询问模型…
            </p>
          ) : null}

          {discovery.phase === "failed" ? (
            <SettingsNote tone="warning">{discovery.message}</SettingsNote>
          ) : null}

          {discovery.phase === "ready" ? (
            <div className="flex min-w-0 flex-col gap-2 rounded-xl bg-background/60 p-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <Input
                  value={filter}
                  onChange={(event) => {
                    setFilter(event.target.value)
                  }}
                  placeholder="筛选模型 ID"
                  autoComplete="off"
                  spellCheck={false}
                  className="h-7 min-w-40 flex-1 font-mono text-[11px]"
                />
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  className="text-muted-foreground"
                  onClick={() => {
                    setPicked(filtered)
                  }}
                >
                  全选
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  className="text-muted-foreground"
                  onClick={() => {
                    setPicked([])
                  }}
                >
                  清空
                </Button>
              </div>

              <div className="flex max-h-48 flex-col gap-0.5 overflow-y-auto">
                {filtered.length === 0 ? (
                  <p className="px-1 py-2 text-[11px] text-muted-foreground">
                    没有匹配「{filter}」的模型。
                  </p>
                ) : (
                  filtered.map((model) => (
                    <label
                      key={model}
                      className="flex cursor-pointer items-center gap-2 rounded-lg px-1.5 py-1 transition-colors duration-200 hover:bg-foreground/[0.04] motion-reduce:transition-none"
                    >
                      <Checkbox
                        checked={picked.includes(model)}
                        onCheckedChange={() => {
                          togglePicked(model)
                        }}
                      />
                      <span className="truncate font-mono text-[11px] text-muted-foreground">
                        {model}
                      </span>
                    </label>
                  ))
                )}
              </div>

              <div className="flex items-center justify-between gap-2">
                <span className="text-[11px] text-muted-foreground">
                  已选 {picked.length} / {discovered.length} 个
                </span>
                <div className="flex items-center gap-1">
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    className="text-muted-foreground"
                    onClick={() => {
                      setDiscovery({ phase: "idle" })
                      setPicked([])
                    }}
                  >
                    取消
                  </Button>
                  <Button
                    type="button"
                    size="xs"
                    disabled={picked.length === 0}
                    className="bg-foreground text-background hover:bg-foreground/90"
                    onClick={handleApplyDiscovery}
                  >
                    更新列表
                  </Button>
                </div>
              </div>
            </div>
          ) : null}

          {mergedModels.length === 0 ? (
            <div className="flex flex-col gap-1 rounded-xl border border-dashed border-border/60 px-3 py-3">
              <p className="text-[13px] leading-snug">还没有任何模型</p>
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-1">
              {mergedModels.map((model) => {
                const fromManual = manualIds.includes(model)
                const removable = models.includes(model)
                return (
                  <Chip
                    key={model}
                    tone="neutral"
                    title={
                      removable
                        ? "点击移除"
                        : "来自手填清单，清掉下面文本框里的那一行即可"
                    }
                    className={cn(
                      "font-mono",
                      removable && "cursor-pointer hover:bg-foreground/[0.10]"
                    )}
                  >
                    {removable ? (
                      <button
                        type="button"
                        className="cursor-pointer"
                        onClick={() => {
                          setModels((current) =>
                            current.filter((item) => item !== model)
                          )
                        }}
                      >
                        {model}
                      </button>
                    ) : (
                      <span>{model}</span>
                    )}
                    {fromManual && !removable ? (
                      <span className="text-[11px] opacity-60">手填</span>
                    ) : null}
                  </Chip>
                )
              })}
              <span className="font-mono text-[11px] text-muted-foreground">
                共 {mergedModels.length} / {data.max_models}
              </span>
            </div>
          )}

          <Collapsible open={manualOpen} onOpenChange={setManualOpen}>
            <CollapsibleTrigger
              type="button"
              className="inline-flex w-fit items-center gap-1 rounded-full px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.04] hover:text-foreground motion-reduce:transition-none"
            >
              <ChevronRightIcon
                className={cn(
                  "size-3 transition-transform duration-200 motion-reduce:transition-none",
                  manualOpen && "rotate-90"
                )}
              />
              手填模型 ID（每行一个）
            </CollapsibleTrigger>
            <CollapsibleContent className={collapsePanel}>
              <div className="flex flex-col gap-1.5 pt-2">
                <Textarea
                  value={manualText}
                  onChange={(event) => {
                    setManualText(event.target.value)
                  }}
                  spellCheck={false}
                  placeholder={"qwen2.5-7b-instruct\nbge-m3"}
                  className="min-h-20 font-mono text-[11px]"
                />
                <p className="text-[11px] leading-relaxed text-muted-foreground">
                  目录外的 ID 也能用（已解析 {manualIds.length} 个）。
                </p>
              </div>
            </CollapsibleContent>
          </Collapsible>

          <Collapsible open={balanceOpen} onOpenChange={setBalanceOpen}>
            <CollapsibleTrigger
              type="button"
              className="inline-flex w-fit items-center gap-1 rounded-full px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.04] hover:text-foreground motion-reduce:transition-none"
            >
              <ChevronRightIcon
                className={cn(
                  "size-3 transition-transform duration-200 motion-reduce:transition-none",
                  balanceOpen && "rotate-90"
                )}
              />
              余额查询（可选）{balanceOn ? "· 已开启" : ""}
            </CollapsibleTrigger>
            <CollapsibleContent className={collapsePanel}>
              <div className="flex flex-col gap-3 pt-2">
                <label className="flex items-start gap-2 text-[11px] leading-relaxed text-muted-foreground">
                  <Checkbox
                    checked={balanceOn}
                    onCheckedChange={() => {
                      setBalanceOn((current) => !current)
                    }}
                  />
                  每次模型调用前后各读一次余额，用差值估算这次花了多少
                </label>

                {balanceOn ? (
                  <>
                    <div className="grid gap-3 sm:grid-cols-2">
                      <Field className="gap-1.5">
                        <FieldLabel className={formLabel} htmlFor="balance-preset">
                          查询方式
                        </FieldLabel>
                        <Select
                          value={balancePreset}
                          onValueChange={setBalancePreset}
                        >
                          <SelectTrigger id="balance-preset">
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="openai-billing">
                              one-api 类中转站
                            </SelectItem>
                            <SelectItem value="deepseek">DeepSeek 官方</SelectItem>
                            <SelectItem value="custom">自定义接口</SelectItem>
                          </SelectContent>
                        </Select>
                        <FieldDescription>
                          {balancePreset === "openai-billing"
                            ? "走 /dashboard/billing/subscription 与 usage，额度减已用"
                            : balancePreset === "deepseek"
                              ? "走 /user/balance，取 total_balance"
                              : "自己填地址与 JSON 路径，按 per_unit 换算"}
                        </FieldDescription>
                      </Field>

                      <Field className="gap-1.5">
                        <FieldLabel className={formLabel} htmlFor="balance-unit">
                          余额单位
                        </FieldLabel>
                        <Select value={balanceUnit} onValueChange={setBalanceUnit}>
                          <SelectTrigger id="balance-unit">
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="usd">美元（USD）</SelectItem>
                            <SelectItem value="cny">人民币（CNY）</SelectItem>
                          </SelectContent>
                        </Select>
                        <FieldDescription>
                          不换算汇率：人民币与美元分开显示
                        </FieldDescription>
                      </Field>
                    </div>

                    {balancePreset === "custom" ? (
                      <>
                        <Field className="gap-1.5">
                          <FieldLabel
                            className={formLabel}
                            htmlFor="balance-url"
                          >
                            余额接口地址
                          </FieldLabel>
                          <Input
                            id="balance-url"
                            value={balanceUrl}
                            onChange={(event) => {
                              setBalanceUrl(event.target.value)
                            }}
                            spellCheck={false}
                            placeholder="/api/credits 或 https://gw.example/credits"
                            className="font-mono text-[12px]"
                          />
                          <FieldDescription>
                            以 / 开头则拼在 API 地址后面
                          </FieldDescription>
                        </Field>

                        <div className="grid gap-3 sm:grid-cols-2">
                          <Field className="gap-1.5">
                            <FieldLabel
                              className={formLabel}
                              htmlFor="balance-path"
                            >
                              JSON 路径
                            </FieldLabel>
                            <Input
                              id="balance-path"
                              value={balancePath}
                              onChange={(event) => {
                                setBalancePath(event.target.value)
                              }}
                              spellCheck={false}
                              placeholder="data.balance"
                              className="font-mono text-[12px]"
                            />
                            <FieldDescription>
                              留空表示响应本身就是数字
                            </FieldDescription>
                          </Field>

                          <Field className="gap-1.5">
                            <FieldLabel
                              className={formLabel}
                              htmlFor="balance-per-unit"
                            >
                              换算比例
                            </FieldLabel>
                            <Input
                              id="balance-per-unit"
                              value={balancePerUnit}
                              onChange={(event) => {
                                setBalancePerUnit(event.target.value)
                              }}
                              inputMode="decimal"
                              placeholder="100"
                              className="font-mono text-[12px]"
                            />
                            <FieldDescription>
                              返回值 ÷ 这个数 = 金额（分 → 美元填 100）
                            </FieldDescription>
                          </Field>
                        </div>
                      </>
                    ) : null}

                    <p className="text-[11px] leading-relaxed text-muted-foreground">
                      采集在后台线程里做，查询失败不影响聊天；余额快照存
                      data/balance.sqlite3。
                    </p>
                  </>
                ) : null}
              </div>
            </CollapsibleContent>
          </Collapsible>

          {tooManyModels ? (
            <FieldError>
              模型数超过上限 {data.max_models} 个，请先删掉一些。
            </FieldError>
          ) : null}
        </div>
      </FieldGroup>

      {saveError ? (
        <div className="mt-3">
          <SettingsNote tone="warning">{saveError}</SettingsNote>
        </div>
      ) : null}

      <div className="mt-3 flex items-center justify-end gap-2 border-t border-border/60 pt-3">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="text-muted-foreground"
          disabled={saving}
          onClick={onClose}
        >
          取消
        </Button>
        <Button
          type="button"
          size="sm"
          className="bg-foreground text-background hover:bg-foreground/90"
          disabled={!canSave}
          onClick={() => void handleSave()}
        >
          {saving ? <LoaderCircleIcon className="animate-spin" /> : null}
          {creating ? "创建提供商" : "保存"}
        </Button>
      </div>
    </div>
  )
}

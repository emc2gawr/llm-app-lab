import { useState, type Dispatch, type SetStateAction } from "react"
import { toast } from "sonner"

import {
  createProvider,
  updateProvider,
  type BalanceConfigPublic,
  type ProviderListResponse,
  type ProviderPublic,
} from "@/lib/api"

import { PROTOCOL_OPENAI_CHAT } from "./labels"
import {
  messageOf,
  mergeModels,
  parseManualIds,
  PROVIDER_ID_PATTERN,
  sameBalanceConfig,
} from "./utils"

/** 一次「获取可用模型」的结果 —— 只对这一次点击有意义，所以由表单自己持。 */
export type Discovery =
  | { phase: "idle" }
  | { phase: "loading" }
  | { phase: "ready"; models: string[] }
  | { phase: "failed"; message: string }

/** 发现结果：`models` 是上游给的清单，`error` 是上游给的人话（不是 HTTP 失败）。 */
export type DiscoverResult = { models: string[]; error: string | null }

/** 用**已保存的** provider 去问（编辑态：密钥不出服务端）。 */
export type DiscoverSaved = (providerId: string) => Promise<DiscoverResult>

/** 用表单里还没保存的值去问（新增态：没有 id 可指）。 */
export type DiscoverDraft = (input: {
  base_url: string
  protocol: string
  api_key?: string
}) => Promise<DiscoverResult>

export type UseProviderFormOptions = {
  mode: "create" | "edit"
  editing?: ProviderPublic
  data: ProviderListResponse
  discoverSaved: DiscoverSaved
  discoverDraft: DiscoverDraft
  onSaved: () => void
  /**
   * 保存失败的额外通知（可选）。
   *
   * 用来区分「输入错了」（422，留在表单上改）与「目标没了」（404，该关掉
   * 表单刷新）。错误文案本身仍然由 `saveError` 显示，这里只做副作用。
   */
  onSaveError?: (error: unknown) => void
}

/**
 * 表单的全部状态与动作。
 *
 * 抽成 hook 是为了让**设置页与控制台共用一套字段语义**（F1）：两边可以各自
 * 组装布局，但「留空=不改密钥」「balance 关闭=提交 null」「手填与候选合并后
 * 去重」这些容易写歪的规则只有一份实现。
 *
 * 返回的字段名与原先 `providers-section.tsx` 里的局部变量**逐字一致**，所以
 * 设置页那一侧的 JSX 可以一行不改地搬到 `form.xxx` 上。
 */
export type ProviderFormApi = {
  creating: boolean
  editing?: ProviderPublic
  data: ProviderListResponse

  id: string
  setId: Dispatch<SetStateAction<string>>
  label: string
  setLabel: Dispatch<SetStateAction<string>>
  baseUrl: string
  setBaseUrl: Dispatch<SetStateAction<string>>
  protocol: string
  setProtocol: Dispatch<SetStateAction<string>>
  apiKey: string
  setApiKey: Dispatch<SetStateAction<string>>
  revealKey: boolean
  setRevealKey: Dispatch<SetStateAction<boolean>>

  models: string[]
  setModels: Dispatch<SetStateAction<string[]>>
  manualText: string
  setManualText: Dispatch<SetStateAction<string>>
  manualOpen: boolean
  setManualOpen: Dispatch<SetStateAction<boolean>>

  balanceOpen: boolean
  setBalanceOpen: Dispatch<SetStateAction<boolean>>
  balanceOn: boolean
  setBalanceOn: Dispatch<SetStateAction<boolean>>
  balancePreset: string
  setBalancePreset: Dispatch<SetStateAction<string>>
  balanceUnit: string
  setBalanceUnit: Dispatch<SetStateAction<string>>
  balanceUrl: string
  setBalanceUrl: Dispatch<SetStateAction<string>>
  balancePath: string
  setBalancePath: Dispatch<SetStateAction<string>>
  balancePerUnit: string
  setBalancePerUnit: Dispatch<SetStateAction<string>>

  discovery: Discovery
  setDiscovery: Dispatch<SetStateAction<Discovery>>
  picked: string[]
  setPicked: Dispatch<SetStateAction<string[]>>
  filter: string
  setFilter: Dispatch<SetStateAction<string>>

  saving: boolean
  saveError: string | null

  trimmedId: string
  trimmedBaseUrl: string
  manualIds: string[]
  mergedModels: string[]
  idMalformed: boolean
  idTaken: boolean
  tooManyModels: boolean
  canSave: boolean
  discovered: string[]
  filtered: string[]

  handleDiscover: () => Promise<void>
  togglePicked: (model: string) => void
  handleApplyDiscovery: () => void
  balancePayload: () => BalanceConfigPublic | null
  handleSave: () => Promise<void>
}

export function useProviderForm({
  mode,
  editing,
  data,
  discoverSaved,
  discoverDraft,
  onSaved,
  onSaveError,
}: UseProviderFormOptions): ProviderFormApi {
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

  const idMalformed =
    creating && trimmedId !== "" && !PROVIDER_ID_PATTERN.test(trimmedId)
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
        }
        // 没动过余额配置就不带这个字段：PATCH 里「不传」= 后端保持原配置。
        // 原样回传表单值也能用，但那样一旦表单没覆盖到某个字段就会把它写回去。
        const nextBalance = balancePayload()
        if (!sameBalanceConfig(nextBalance, editing.balance)) {
          patch.balance = nextBalance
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
      onSaveError?.(error)
    } finally {
      setSaving(false)
    }
  }

  return {
    creating,
    editing,
    data,
    id,
    setId,
    label,
    setLabel,
    baseUrl,
    setBaseUrl,
    protocol,
    setProtocol,
    apiKey,
    setApiKey,
    revealKey,
    setRevealKey,
    models,
    setModels,
    manualText,
    setManualText,
    manualOpen,
    setManualOpen,
    balanceOpen,
    setBalanceOpen,
    balanceOn,
    setBalanceOn,
    balancePreset,
    setBalancePreset,
    balanceUnit,
    setBalanceUnit,
    balanceUrl,
    setBalanceUrl,
    balancePath,
    setBalancePath,
    balancePerUnit,
    setBalancePerUnit,
    discovery,
    setDiscovery,
    picked,
    setPicked,
    filter,
    setFilter,
    saving,
    saveError,
    trimmedId,
    trimmedBaseUrl,
    manualIds,
    mergedModels,
    idMalformed,
    idTaken,
    tooManyModels,
    canSave,
    discovered,
    filtered,
    handleDiscover,
    togglePicked,
    handleApplyDiscovery,
    balancePayload,
    handleSave,
  }
}

/**
 * 设置抽屉 ·「模型提供商」页。
 *
 * 三件事按顺序发生：列表（已有 provider）→ 表单（新建 / 编辑）→ 删除确认。
 * 没有路由也没有独立页面：这是配置，用户改完就走，不值得占一个 tab
 * （交接文档 §0.3 记的「5 tab 被推翻两次最终 4 页」，加第五个 tab 是倒退）。
 *
 * **密钥只写不读**这条底线在界面上体现成这样：
 * - 编辑已有 provider 时，密钥框显示的是「已保存（sk-…a1b2）」而不是明文，
 *   留空提交 = 不改。想换就整把重填，想清掉得删了重建。
 * - 没有「查看 / 复制密钥」按钮 —— 后端回不出明文，界面也不该假装能。
 *
 * 为什么删除要二次确认而不用 `window.confirm`：这个仓库没有 dialog.tsx
 * （`sheet.tsx` 是基于 Radix Dialog 封装的），弹一个原生 confirm 会在
 * 深色主题里出现一块白底系统框，和整个界面割裂。所以用**行内确认**：
 * 点「删除」后这一行变成「确定删除 · 取消」，再点才算。少一次弹窗，
 * 也多一次真正的停顿。
 */

import { useState } from "react"
import {
  CircleAlertIcon,
  CircleCheckIcon,
  GlobeIcon,
  LoaderCircleIcon,
  PencilIcon,
  PlusIcon,
  SparklesIcon,
  Trash2Icon,
} from "lucide-react"
import { toast } from "sonner"

import { StateError, StateLoading } from "@/components/state"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Field,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Separator } from "@/components/ui/separator"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { useProviders } from "@/features/settings/use-providers"
import {
  ApiError,
  createProvider,
  deleteProvider,
  discoverProviderModels,
  updateProvider,
  type ProviderInput,
  type ProviderPublic,
} from "@/lib/api"
import { cn } from "cn"

/** 表单的两种形态：新建 / 编辑一个已有的。 */
type FormMode = { kind: "create" } | { kind: "edit"; provider: ProviderPublic }

export function ProvidersSection() {
  const { state, refresh } = useProviders()
  const [mode, setMode] = useState<FormMode | null>(null)

  if (state.phase === "loading") {
    return <StateLoading rows={3} />
  }
  if (state.phase === "error") {
    return <StateError error={state.error} onRetry={refresh} />
  }

  const { providers, reserved_ids, protocols, max_models } = state.data

  return (
    <div className="flex flex-col gap-4">
      <p className="text-muted-foreground text-sm">
        在默认模型之外，再挂几个 OpenAI Chat Completions 兼容的服务。
        新增后模型会以{" "}
        <code className="font-mono text-xs">provider-id/模型名</code>{" "}
        的形式出现在对话页的选择器里。
      </p>

      {providers.length === 0 ? (
        <p className="rounded-lg border border-dashed px-3 py-6 text-center text-muted-foreground text-sm">
          还没有自定义提供商
        </p>
      ) : (
        <ul className="flex flex-col gap-1.5">
          {providers.map((provider) => (
            <ProviderRow
              key={provider.id}
              provider={provider}
              editing={mode?.kind === "edit" && mode.provider.id === provider.id}
              onEdit={() => {
                setMode({ kind: "edit", provider })
              }}
              onDeleted={() => {
                setMode(null)
                refresh()
              }}
            />
          ))}
        </ul>
      )}

      {mode === null ? (
        <Button
          variant="outline"
          size="sm"
          className="self-start"
          onClick={() => {
            setMode({ kind: "create" })
          }}
        >
          <PlusIcon />
          新建提供商
        </Button>
      ) : (
        <ProviderForm
          key={mode.kind === "edit" ? mode.provider.id : "create"}
          mode={mode}
          reservedIds={reserved_ids}
          protocols={protocols}
          maxModels={max_models}
          onCancel={() => {
            setMode(null)
          }}
          onSaved={() => {
            setMode(null)
            refresh()
          }}
        />
      )}
    </div>
  )
}

/**
 * 一行已有 provider。
 *
 * 状态用「图标 + 文字」而不是一个彩色圆点：这套主题是纯 neutral 的，
 * 没有 success 色板，只靠颜色既不够区分也过不了无障碍检查（同 nav-user）。
 */
function ProviderRow({
  provider,
  editing,
  onEdit,
  onDeleted,
}: {
  provider: ProviderPublic
  editing: boolean
  onEdit: () => void
  onDeleted: () => void
}) {
  const [confirming, setConfirming] = useState(false)
  const [deleting, setDeleting] = useState(false)

  async function handleDelete() {
    setDeleting(true)
    try {
      await deleteProvider(provider.id)
      toast.success(`已删除 ${provider.label}`)
      onDeleted()
    } catch (error) {
      const apiError =
        error instanceof ApiError
          ? error
          : new ApiError("internal_error", "删除失败")
      toast.error(apiError.displayMessage)
      setDeleting(false)
      setConfirming(false)
    }
  }

  return (
    <li
      className={cn(
        "flex flex-col gap-1.5 rounded-lg border px-2.5 py-2",
        editing && "border-ring"
      )}
    >
      <div className="flex items-center gap-2">
        <GlobeIcon className="size-3.5 shrink-0 text-muted-foreground" />
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <div className="flex min-w-0 items-center gap-1.5">
            <span className="truncate font-medium text-sm">
              {provider.label}
            </span>
            <span className="shrink-0 font-mono text-muted-foreground text-xs">
              {provider.id}
            </span>
          </div>
          <span
            className="truncate font-mono text-muted-foreground text-xs"
            title={provider.base_url}
          >
            {provider.base_url}
          </span>
        </div>

        {confirming ? (
          <div className="flex shrink-0 items-center gap-1">
            <Button
              variant="destructive"
              size="xs"
              disabled={deleting}
              onClick={() => void handleDelete()}
            >
              {deleting ? <LoaderCircleIcon className="animate-spin" /> : null}
              确定删除
            </Button>
            <Button
              variant="ghost"
              size="xs"
              disabled={deleting}
              onClick={() => {
                setConfirming(false)
              }}
            >
              取消
            </Button>
          </div>
        ) : (
          <div className="flex shrink-0 items-center gap-1">
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={`编辑 ${provider.label}`}
              title="编辑"
              disabled={editing}
              onClick={onEdit}
            >
              <PencilIcon />
            </Button>
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={`删除 ${provider.label}`}
              title="删除"
              onClick={() => {
                setConfirming(true)
              }}
            >
              <Trash2Icon />
            </Button>
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        <Badge variant={provider.has_key ? "secondary" : "outline"}>
          {provider.has_key ? (
            <CircleCheckIcon />
          ) : (
            <CircleAlertIcon />
          )}
          {provider.has_key ? provider.key_hint : "未配置密钥"}
        </Badge>
        <Badge variant="outline">
          {provider.models.length > 0
            ? `${provider.models.length} 个模型`
            : "未登记模型"}
        </Badge>
      </div>
    </li>
  )
}

/** 新建 / 编辑表单。挂载时按 `mode` 初始化，不做后续同步（key 会保证重挂）。 */
function ProviderForm({
  mode,
  reservedIds,
  protocols,
  maxModels,
  onCancel,
  onSaved,
}: {
  mode: FormMode
  reservedIds: string[]
  protocols: string[]
  maxModels: number
  onCancel: () => void
  onSaved: () => void
}) {
  const editing = mode.kind === "edit" ? mode.provider : null

  const [id, setId] = useState(editing?.id ?? "")
  const [label, setLabel] = useState(editing?.label ?? "")
  const [baseUrl, setBaseUrl] = useState(editing?.base_url ?? "")
  const [protocol, setProtocol] = useState(editing?.protocol ?? protocols[0] ?? "openai-chat")
  // 编辑时初始为空：空 = 不改密钥。这不是「忘了填」，是刻意的默认值。
  const [apiKey, setApiKey] = useState("")
  const [modelsText, setModelsText] = useState(
    (editing?.models ?? []).join("\n")
  )
  const [saving, setSaving] = useState(false)
  const [discovering, setDiscovering] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const trimmedId = id.trim()
  const idTaken = !editing && reservedIds.includes(trimmedId)
  const models = modelsText
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0)

  // 客户端只做「明显错」的拦截，真正的规则在服务端：
  // 前后端各写一份正则必然漂移，所以这里只做空值与保留名的即时提示。
  const canSave =
    trimmedId.length > 0 &&
    baseUrl.trim().length > 0 &&
    !idTaken &&
    !saving &&
    models.length <= maxModels &&
    (editing !== null || protocols.includes(protocol))

  async function handleDiscover() {
    if (!editing) {
      // 还没保存过就没有可用的 base_url/api_key 组合 —— 密钥只在服务端。
      // 所以「获取模型」必须先保存一次。这是「只写不读」的直接后果，说明白。
      setError("先保存一次提供商，再回来获取模型（密钥不会回传到浏览器）")
      return
    }
    setDiscovering(true)
    setError(null)
    try {
      const result = await discoverProviderModels(editing.id)
      if (result.error) {
        setError(`获取失败：${result.error}`)
        return
      }
      if (result.models.length === 0) {
        setError("上游没有返回任何模型")
        return
      }
      // 合并而不是覆盖：用户手填过的 ID 上游可能没有（自定义别名），
      // 覆盖会把它抹掉。
      const merged = [
        ...new Set([
          ...modelsText
            .split("\n")
            .map((line) => line.trim())
            .filter((line) => line.length > 0),
          ...result.models,
        ]),
      ]
      setModelsText(merged.join("\n"))
      toast.success(`获取到 ${result.models.length} 个模型`)
    } catch (err) {
      const apiError =
        err instanceof ApiError ? err : new ApiError("internal_error", "获取失败")
      setError(apiError.displayMessage)
    } finally {
      setDiscovering(false)
    }
  }

  async function handleSave() {
    setSaving(true)
    setError(null)
    const payload: ProviderInput = {
      id: trimmedId,
      label: label.trim() || trimmedId,
      base_url: baseUrl.trim(),
      protocol,
      api_key: apiKey.trim(),
      models,
    }
    try {
      if (editing) {
        await updateProvider(editing.id, {
          label: payload.label,
          base_url: payload.base_url,
          protocol: payload.protocol,
          // 空串 = 不改（后端 PATCH 的约定），所以这里可以放心传。
          api_key: payload.api_key,
          models: payload.models,
        })
        toast.success(`已更新 ${payload.label}`)
      } else {
        await createProvider(payload)
        toast.success(`已创建 ${payload.label}`)
      }
      onSaved()
    } catch (err) {
      const apiError =
        err instanceof ApiError
          ? err
          : new ApiError("internal_error", "保存失败")
      setError(apiError.displayMessage)
      setSaving(false)
    }
  }

  return (
    <div className="flex flex-col gap-4 rounded-lg border p-3">
      <div className="flex items-center gap-1.5">
        <SparklesIcon className="size-3.5 text-muted-foreground" />
        <span className="font-medium text-sm">
          {editing ? `编辑 ${editing.label}` : "新建提供商"}
        </span>
      </div>

      <FieldGroup>
        <Field>
          <FieldLabel htmlFor="provider-id">Provider ID</FieldLabel>
          <Input
            id="provider-id"
            value={trimmedId}
            // 编辑时不让改 id：它是模型前缀，改了等于把已有的模型名全部作废，
            // 用户还得回去重选模型。真想换就删了重建。
            disabled={editing !== null}
            onChange={(event) => {
              setId(event.target.value)
            }}
            placeholder="acme-gateway"
            autoComplete="off"
            spellCheck={false}
            className="font-mono"
          />
          <FieldDescription>
            小写字母开头，只能含小写字母、数字和连字符。同时是模型前缀
            （<code className="font-mono">acme-gateway/gpt-4o-mini</code>）。
          </FieldDescription>
          {idTaken ? (
            <FieldError>
              这个名字是内置提供商保留的：{reservedIds.join("、")}
            </FieldError>
          ) : null}
        </Field>

        <Field>
          <FieldLabel htmlFor="provider-label">显示名称</FieldLabel>
          <Input
            id="provider-label"
            value={label}
            onChange={(event) => {
              setLabel(event.target.value)
            }}
            placeholder="留空则用 ID"
          />
        </Field>

        <Field>
          <FieldLabel htmlFor="provider-url">API 地址</FieldLabel>
          <Input
            id="provider-url"
            value={baseUrl}
            onChange={(event) => {
              setBaseUrl(event.target.value)
            }}
            placeholder="https://gateway.example/v1"
            autoComplete="off"
            spellCheck={false}
            className="font-mono"
          />
          <FieldDescription>
            到 <code className="font-mono">/v1</code> 为止，不带{" "}
            <code className="font-mono">/chat/completions</code>。
          </FieldDescription>
        </Field>

        <Field>
          <FieldLabel htmlFor="provider-protocol">API 协议</FieldLabel>
          <Select
            value={protocol}
            onValueChange={setProtocol}
            disabled={protocols.length <= 1}
          >
            <SelectTrigger id="provider-protocol" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {protocols.map((item) => (
                <SelectItem key={item} value={item}>
                  {item === "openai-chat"
                    ? "OpenAI Chat Completions"
                    : item}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {protocols.length <= 1 ? (
            <FieldDescription>目前只有这一种协议。</FieldDescription>
          ) : null}
        </Field>

        <Field>
          <FieldLabel htmlFor="provider-key">API 密钥</FieldLabel>
          <Input
            id="provider-key"
            // 同 token 输入框：用 text + CSS 遮蔽，避免被浏览器密码管理器接管。
            type="text"
            value={apiKey}
            onChange={(event) => {
              setApiKey(event.target.value)
            }}
            placeholder={
              editing?.has_key
                ? `已保存 ${editing.key_hint}，留空则不改`
                : "粘贴该服务的 API 密钥"
            }
            autoComplete="off"
            spellCheck={false}
            className="font-mono [-webkit-text-security:disc]"
          />
          <FieldDescription>
            仅存在服务端，不回传到浏览器；这里留空提交表示不修改。
          </FieldDescription>
        </Field>

        <Separator />

        <Field>
          <div className="flex items-center justify-between gap-2">
            <FieldLabel htmlFor="provider-models">模型目录</FieldLabel>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              disabled={discovering}
              onClick={() => void handleDiscover()}
            >
              {discovering ? (
                <LoaderCircleIcon className="animate-spin" />
              ) : null}
              获取可用模型
            </Button>
          </div>
          <textarea
            id="provider-models"
            value={modelsText}
            onChange={(event) => {
              setModelsText(event.target.value)
            }}
            rows={4}
            placeholder={"每行一个模型 ID，例如：\ngpt-4o-mini\nqwen-plus"}
            spellCheck={false}
            className={cn(
              "flex min-h-20 w-full resize-y rounded-lg border border-input bg-transparent px-2.5 py-2",
              "font-mono text-xs outline-none transition-colors",
              "placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50",
              "dark:bg-input/30"
            )}
          />
          <FieldDescription>
            {models.length > 0
              ? `${models.length} 个模型（上限 ${maxModels}）`
              : "不填也可以：目录外的 ID 仍可直接在请求里发送。"}
          </FieldDescription>
        </Field>
      </FieldGroup>

      {error ? <FieldError>{error}</FieldError> : null}

      <div className="flex items-center justify-end gap-2">
        <Button variant="outline" size="sm" disabled={saving} onClick={onCancel}>
          取消
        </Button>
        <Button
          size="sm"
          disabled={!canSave}
          onClick={() => void handleSave()}
        >
          {saving ? <LoaderCircleIcon className="animate-spin" /> : null}
          {editing ? "保存" : "创建提供商"}
        </Button>
      </div>
    </div>
  )
}

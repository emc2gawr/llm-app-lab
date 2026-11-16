/**
 * 设置弹窗里的「向量与精排」分区。
 *
 * ## 这一页的主要产出不是「改了什么」，而是「改完会发生什么」
 *
 * 后端 `GET /v1/index-info` 的 docstring 把话说得很直：换了 embedding 之后，
 * 新查询与库里的旧向量不在同一个空间里 —— 余弦距离照样算得出来、接口照样
 * 返回 200，但排序是噪声。「看起来正常的错答案」比直接报错恶劣。所以这一页
 * 最显眼的位置放的是**索引状态**（`fresh` / `stale` / `unknown`），而不是表单：
 * 用户先要知道自己现在处在哪种情况，再决定要不要动。
 *
 * `unknown`（没连上数据库、核对不了）在本机没有 postgres 时是必然出现的，
 * 所以它不是错误态：不说「一致」也不说「不一致」，只说核对不了。
 *
 * ## 草稿态
 *
 * 所有控件改的是本地 `draft`，**点保存之前不写入任何东西**。这不是洁癖：
 * 这一页有六个字段会一起决定一条检索链路，改一半（比如只换了模型名、没换
 * provider）比不改更糟。动作行里的「取消」把草稿丢回服务端值，不需要二次确认
 * —— 被丢弃的只是还没保存的输入。
 *
 * 写操作走 `use-rag-settings.ts`（`save` / `clear`）。它们成功时用响应体直接
 * 替换 state，不再补一次 GET（同 `lib/app-state.ts` 的 `applyWorkspace`）。
 *
 * ## 为什么不导出别的东西
 *
 * `react-refresh/only-export-components`：这个文件只导出 `RagSection`，
 * 小工具（`draftFrom` / `buildPatch`）与子组件都留在文件内部不导出。
 */

import { useState } from "react"
import {
  DownloadIcon,
  LoaderCircleIcon,
  RotateCcwIcon,
} from "lucide-react"
import { toast } from "sonner"

import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import {
  SettingsGroup,
  SettingsNote,
  SettingsPageHeader,
  SettingsRow,
  SettingsStack,
  StatusDot,
} from "@/features/settings/settings-chrome"
import { useRagSettings } from "@/features/settings/use-rag-settings"
import {
  ApiError,
  discoverRagModels,
  type RagEmbeddingProvider,
  type RagRerankProvider,
  type RagSettingsInput,
  type RagSettingsResponse,
} from "@/lib/api"
import { useAppState } from "@/lib/app-state"
import { cn } from "cn"

/** 候选条数的可编辑范围。与后端 `rerank_candidates` 的校验保持一致。 */
const CANDIDATES_MIN = 1
const CANDIDATES_MAX = 100
/** 候选 chips 先露几个，其余折起来 —— 本地 LM Studio 一次能回几十个。 */
const CHIPS_BEFORE_FOLD = 6

type EmbeddingOption = {
  value: RagEmbeddingProvider
  label: string
  hint: string
}

const EMBEDDING_OPTIONS: EmbeddingOption[] = [
  {
    value: "api",
    label: "云端 API",
    hint: "走远程 OpenAI 兼容的 embeddings 接口：质量最好，按量计费，依赖网络。",
  },
  {
    value: "local",
    label: "本地服务",
    hint: "本机跑的推理服务（LM Studio / Ollama）：不出网，首次加载模型较慢。",
  },
  {
    value: "hash",
    label: "离线确定性",
    hint: "不调模型，纯哈希向量。只够冒烟测试跑通链路，检索质量很低。",
  },
]

const RERANK_OPTIONS: Array<{
  value: RagRerankProvider
  label: string
  hint: string
}> = [
  {
    value: "api",
    label: "云端 API",
    hint: "远程 rerank 接口，精度高、按量计费。",
  },
  {
    value: "local",
    label: "本地服务",
    hint: "本机推理服务，不出网；小模型在本地跑通常够用。",
  },
]

/**
 * 表单草稿。`rerank_candidates` 存字符串而不是数字：
 * 数字框被清空时值是 `""`，存 number 就得拿一个哨兵值表示「空」，
 * 而空在这个字段里是合法中间态（用户正在重打）。
 */
type Draft = {
  embedding_provider: RagEmbeddingProvider
  embedding_model: string
  rerank_provider: RagRerankProvider
  rerank_model: string
  rerank_candidates: string
  rerank_enabled: boolean
}

function draftFrom(data: RagSettingsResponse): Draft {
  return {
    embedding_provider: data.embedding_provider,
    embedding_model: data.embedding_model,
    rerank_provider: data.rerank_provider,
    rerank_model: data.rerank_model,
    rerank_candidates: String(data.rerank_candidates),
    rerank_enabled: data.rerank_enabled,
  }
}

/** 解析候选条数；越界或空返回 `null`（此时禁用保存，而不是悄悄夹紧）。 */
function parseCandidates(raw: string): number | null {
  const value = Number.parseInt(raw, 10)
  if (Number.isNaN(value) || value < CANDIDATES_MIN || value > CANDIDATES_MAX) {
    return null
  }
  return value
}

function sameDraft(a: Draft, b: Draft): boolean {
  return (
    a.embedding_provider === b.embedding_provider &&
    a.embedding_model.trim() === b.embedding_model.trim() &&
    a.rerank_provider === b.rerank_provider &&
    a.rerank_model.trim() === b.rerank_model.trim() &&
    parseCandidates(a.rerank_candidates) ===
      parseCandidates(b.rerank_candidates) &&
    a.rerank_enabled === b.rerank_enabled
  )
}

/**
 * 只提交真的变了的字段。
 *
 * 两个必须分开的语义（见 `RagSettingsInput` 的注释）：字段**缺省** = 不改；
 * 传 `null` = 清掉这条覆盖、回落到 `.env`。所以「我把模型名清空了」应该是
 * `null`（明确表达「我要默认值」），而不是 `""`（那会被当成一个空模型名）。
 */
function buildPatch(draft: Draft, data: RagSettingsResponse): RagSettingsInput {
  const base = draftFrom(data)
  const patch: RagSettingsInput = {}

  if (draft.embedding_provider !== base.embedding_provider) {
    patch.embedding_provider = draft.embedding_provider
  }

  const embeddingModel = draft.embedding_model.trim()
  if (embeddingModel !== base.embedding_model.trim()) {
    patch.embedding_model = embeddingModel === "" ? null : embeddingModel
  }

  if (draft.rerank_provider !== base.rerank_provider) {
    patch.rerank_provider = draft.rerank_provider
  }

  const rerankModel = draft.rerank_model.trim()
  if (rerankModel !== base.rerank_model.trim()) {
    patch.rerank_model = rerankModel === "" ? null : rerankModel
  }

  if (draft.rerank_enabled !== base.rerank_enabled) {
    patch.rerank_enabled = draft.rerank_enabled
  }

  const candidates = parseCandidates(draft.rerank_candidates)
  if (candidates !== null && candidates !== parseCandidates(base.rerank_candidates)) {
    patch.rerank_candidates = candidates
  }

  return patch
}

function hasPatch(patch: RagSettingsInput): boolean {
  return Object.keys(patch).length > 0
}

/** 错误文案：422 时 `detail` 是后端给的人话，比笼统的 message 有用。 */
function messageOf(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 422 && typeof error.detail === "string") {
      return error.detail
    }
    return error.displayMessage
  }
  return "无法连接到后端服务"
}

/** 一次「获取可用模型」的结果。**不进任何 hook 的 state**，理由见 hook 头注释。 */
type Discovery =
  | { phase: "idle" }
  | { phase: "loading" }
  | { phase: "ready"; models: string[] }
  | { phase: "failed"; message: string }

export function RagSection() {
  const { state, refresh, save, clear } = useRagSettings()
  const { openSettings } = useAppState()

  if (state.phase === "loading") {
    return (
      <div className="flex min-w-0 flex-col gap-6">
        <SettingsPageHeader
          title="向量与精排"
          description="决定入库和检索用哪个模型。改了 embedding 之后，库里的旧向量会与新查询不在同一空间，需要重灌。"
        />
        <StateLoading rows={4} />
      </div>
    )
  }

  if (state.phase === "error") {
    return (
      <div className="flex min-w-0 flex-col gap-6">
        <SettingsPageHeader
          title="向量与精排"
          description="决定入库和检索用哪个模型。改了 embedding 之后，库里的旧向量会与新查询不在同一空间，需要重灌。"
        />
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

  return (
    <RagEditor
      // key 用不到：保存成功时后台 state 与本地 draft 一起换，见 handleSave。
      data={state.data}
      save={save}
      clear={clear}
    />
  )
}

function RagEditor({
  data,
  save,
  clear,
}: {
  data: RagSettingsResponse
  save: (input: RagSettingsInput) => Promise<RagSettingsResponse>
  clear: () => Promise<RagSettingsResponse>
}) {
  const [draft, setDraft] = useState<Draft>(() => draftFrom(data))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [embeddingDiscovery, setEmbeddingDiscovery] = useState<Discovery>({
    phase: "idle",
  })
  const [rerankDiscovery, setRerankDiscovery] = useState<Discovery>({
    phase: "idle",
  })

  const base = draftFrom(data)
  const dirty = !sameDraft(draft, base)
  const candidatesValid = parseCandidates(draft.rerank_candidates) !== null

  function update(patch: Partial<Draft>) {
    setDraft((current) => ({ ...current, ...patch }))
  }

  async function handleDiscover(which: "embedding" | "rerank") {
    const setDiscovery =
      which === "embedding" ? setEmbeddingDiscovery : setRerankDiscovery
    const provider =
      which === "embedding" ? draft.embedding_provider : draft.rerank_provider
    setDiscovery({ phase: "loading" })
    try {
      const result = await discoverRagModels(provider)
      if (result.error) {
        setDiscovery({ phase: "failed", message: result.error })
        return
      }
      if (result.models.length === 0) {
        setDiscovery({ phase: "failed", message: "上游没有返回任何模型" })
        return
      }
      setDiscovery({ phase: "ready", models: result.models })
    } catch (err: unknown) {
      setDiscovery({ phase: "failed", message: messageOf(err) })
    }
  }

  /**
   * 保存成功后**同时**换掉本地草稿：服务端可能规范化了模型名（比如按
   * `provider/model` 补前缀），本地还拿着原始输入就会立刻显示成「未保存」。
   */
  async function handleSave() {
    const patch = buildPatch(draft, data)
    if (!hasPatch(patch)) {
      return
    }
    setSaving(true)
    setError(null)
    try {
      const saved = await save(patch)
      setDraft(draftFrom(saved))
      const needsReindex =
        saved.embedding_provider !== data.embedding_provider ||
        saved.embedding_model !== data.embedding_model
      toast.success(
        needsReindex
          ? "设置已保存 —— 需要重灌向量后检索才会换到新空间"
          : "设置已保存"
      )
    } catch (err: unknown) {
      setError(messageOf(err))
    } finally {
      setSaving(false)
    }
  }

  /**
   * 恢复单个字段的默认值：只把这一个字段传 `null`。
   *
   * 不用 `clear()` 全清 —— 那样会把用户另外几条还没想还原的覆盖一起抹掉。
   */
  async function handleRestore(field: "embedding_model" | "rerank_model") {
    setSaving(true)
    setError(null)
    try {
      const saved = await save(
        field === "embedding_model"
          ? { embedding_model: null }
          : { rerank_model: null }
      )
      setDraft(draftFrom(saved))
      toast.success("已恢复默认（回落 .env）")
    } catch (err: unknown) {
      setError(messageOf(err))
    } finally {
      setSaving(false)
    }
  }

  async function handleClearAll() {
    setSaving(true)
    setError(null)
    try {
      const saved = await clear()
      setDraft(draftFrom(saved))
      toast.success("已全部恢复默认（回落到 .env）")
    } catch (err: unknown) {
      setError(messageOf(err))
    } finally {
      setSaving(false)
    }
  }

  function handleCancel() {
    setDraft(draftFrom(data))
    setError(null)
    setEmbeddingDiscovery({ phase: "idle" })
    setRerankDiscovery({ phase: "idle" })
  }

  const embeddingHint =
    EMBEDDING_OPTIONS.find((item) => item.value === draft.embedding_provider)
      ?.hint ?? ""
  const rerankHint =
    RERANK_OPTIONS.find((item) => item.value === draft.rerank_provider)?.hint ??
    ""

  return (
    <div className="flex min-w-0 flex-col">
      <SettingsStack>
        <div className="flex items-start justify-between gap-3">
          <SettingsPageHeader
            title="向量与精排"
            description="决定入库和检索用哪个模型。改了 embedding 之后，库里的旧向量会与新查询不在同一空间，需要重灌。"
          />
          {data.overridden.length > 0 ? (
            <span
              className="mt-0.5 inline-flex shrink-0 items-center rounded-full bg-foreground/[0.06] px-2 py-0.5 text-[11px] leading-none text-muted-foreground"
              title={`被 data/rag.json 覆盖的字段：${data.overridden.join("、")}`}
            >
              {data.overridden.length} 项来自 data/rag.json
            </span>
          ) : null}
        </div>

        <IndexStatusBlock data={data} />

        <SettingsGroup
          title="向量模型"
          description="入库与查询都用它。换了之后需要重灌，否则新旧向量不在同一空间。"
        >
          <SettingsRow
            label="后端"
            description="embedding 从哪儿来。"
            align="start"
          >
            {data.overridden.includes("embedding_provider") ? (
              <span className="inline-flex h-5 shrink-0 items-center rounded-full bg-foreground/[0.06] px-2 text-[11px] leading-none text-muted-foreground">
                已覆盖
              </span>
            ) : null}
            <div className="flex w-64 flex-col gap-1.5">
              <Select
                value={draft.embedding_provider}
                onValueChange={(next) => {
                  update({ embedding_provider: next as RagEmbeddingProvider })
                  // 换了服务，之前那份候选列表就不属于它了。
                  setEmbeddingDiscovery({ phase: "idle" })
                }}
              >
                <SelectTrigger className="w-full text-[13px]">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {EMBEDDING_OPTIONS.map((option) => (
                    <SelectItem key={option.value} value={option.value}>
                      {option.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-[11px] leading-relaxed text-muted-foreground">
                {embeddingHint}
              </p>
            </div>
          </SettingsRow>

          <SettingsRow
            label="模型名"
            description="真正会调用的那个模型。清空并保存 = 回落到 .env 的默认值。"
            align="start"
          >
            {data.overridden.includes("embedding_model") ? (
              <StaleOverride
                busy={saving}
                onRestore={() => void handleRestore("embedding_model")}
              />
            ) : null}
            <div className="flex w-[26rem] max-w-full flex-col gap-1.5">
              <div className="flex items-center gap-2">
                <Input
                  value={draft.embedding_model}
                  onChange={(event) => {
                    update({ embedding_model: event.target.value })
                  }}
                  placeholder="text-embedding-3-small"
                  autoComplete="off"
                  spellCheck={false}
                  className="font-mono text-[13px]"
                />
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="shrink-0 px-2 text-[11px] text-muted-foreground"
                  disabled={embeddingDiscovery.phase === "loading"}
                  onClick={() => void handleDiscover("embedding")}
                >
                  {embeddingDiscovery.phase === "loading" ? (
                    <LoaderCircleIcon className="animate-spin" />
                  ) : (
                    <DownloadIcon />
                  )}
                  获取可用模型
                </Button>
              </div>
              <CandidateList
                discovery={embeddingDiscovery}
                onPick={(model) => {
                  update({ embedding_model: model })
                }}
              />
            </div>
          </SettingsRow>

          <SettingsRow
            label="维度"
            description={
              <>
                表结构写死{" "}
                <code className="font-mono">vector({data.dim})</code>
                ，换维度要新增迁移并重灌全部向量 —— 这里不给改。
              </>
            }
          >
            <span className="font-mono text-[13px] tabular-nums">
              {data.dim} 维
            </span>
          </SettingsRow>
        </SettingsGroup>

        <SettingsGroup
          title="精排模型"
          description="可选增强：精排失败时自动降级到粗排结果，不会让检索报错。"
        >
          <SettingsRow
            label="启用精排"
            description="关掉后检索只用粗排；下面的后端与模型会保留但不生效。"
          >
            <Switch
              checked={draft.rerank_enabled}
              onCheckedChange={(checked) => {
                update({ rerank_enabled: checked })
              }}
              aria-label="启用精排"
            />
          </SettingsRow>

          <SettingsRow
            label="后端"
            description="精排服务在哪儿。"
            align="start"
            className={cn(!draft.rerank_enabled && "opacity-50")}
          >
            {data.overridden.includes("rerank_provider") ? (
              <span className="inline-flex h-5 shrink-0 items-center rounded-full bg-foreground/[0.06] px-2 text-[11px] leading-none text-muted-foreground">
                已覆盖
              </span>
            ) : null}
            <div className="flex w-64 flex-col gap-1.5">
              <Select
                value={draft.rerank_provider}
                onValueChange={(next) => {
                  update({ rerank_provider: next as RagRerankProvider })
                  setRerankDiscovery({ phase: "idle" })
                }}
                disabled={!draft.rerank_enabled}
              >
                <SelectTrigger className="w-full text-[13px]">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {RERANK_OPTIONS.map((option) => (
                    <SelectItem key={option.value} value={option.value}>
                      {option.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-[11px] leading-relaxed text-muted-foreground">
                {rerankHint}
              </p>
            </div>
          </SettingsRow>

          <SettingsRow
            label="模型名"
            description="清空并保存 = 回落到 .env 的默认值。"
            align="start"
            className={cn(!draft.rerank_enabled && "opacity-50")}
          >
            {data.overridden.includes("rerank_model") ? (
              <StaleOverride
                busy={saving}
                onRestore={() => void handleRestore("rerank_model")}
              />
            ) : null}
            <div className="flex w-[26rem] max-w-full flex-col gap-1.5">
              <div className="flex items-center gap-2">
                <Input
                  value={draft.rerank_model}
                  onChange={(event) => {
                    update({ rerank_model: event.target.value })
                  }}
                  placeholder="bge-reranker-v2-m3"
                  autoComplete="off"
                  spellCheck={false}
                  disabled={!draft.rerank_enabled}
                  className="font-mono text-[13px]"
                />
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="shrink-0 px-2 text-[11px] text-muted-foreground"
                  disabled={
                    !draft.rerank_enabled ||
                    rerankDiscovery.phase === "loading"
                  }
                  onClick={() => void handleDiscover("rerank")}
                >
                  {rerankDiscovery.phase === "loading" ? (
                    <LoaderCircleIcon className="animate-spin" />
                  ) : (
                    <DownloadIcon />
                  )}
                  获取可用模型
                </Button>
              </div>
              <CandidateList
                discovery={rerankDiscovery}
                onPick={(model) => {
                  update({ rerank_model: model })
                }}
                disabled={!draft.rerank_enabled}
              />
            </div>
          </SettingsRow>

          <SettingsRow
            label="候选条数"
            description="粗排取前 N 条送精排。20 是成本/覆盖率的平衡点；调大覆盖更全，但每次检索更慢也更贵。"
            className={cn(!draft.rerank_enabled && "opacity-50")}
          >
            <Input
              type="number"
              min={CANDIDATES_MIN}
              max={CANDIDATES_MAX}
              value={draft.rerank_candidates}
              onChange={(event) => {
                update({ rerank_candidates: event.target.value })
              }}
              disabled={!draft.rerank_enabled}
              aria-label="候选条数"
              className="w-20 text-center font-mono text-[13px] tabular-nums"
            />
            <span className="font-mono text-[11px] text-muted-foreground">
              条
            </span>
          </SettingsRow>
        </SettingsGroup>

        {error ? <SettingsNote tone="warning">{error}</SettingsNote> : null}
      </SettingsStack>

      <div className="mt-6 flex flex-wrap items-center justify-end gap-2 border-t border-border/60 pt-3">
        <Button
          variant="ghost"
          size="sm"
          className="mr-auto text-muted-foreground"
          disabled={data.overridden.length === 0 || saving}
          onClick={() => void handleClearAll()}
          title="清掉 data/rag.json 里的全部覆盖，整份回落到 .env"
        >
          <RotateCcwIcon />
          全部恢复默认
        </Button>
        <Button
          variant="ghost"
          size="sm"
          className="text-muted-foreground"
          disabled={!dirty || saving}
          onClick={handleCancel}
        >
          取消
        </Button>
        <Button
          size="sm"
          className="bg-foreground text-background hover:bg-foreground/90"
          disabled={!dirty || !candidatesValid || saving}
          onClick={() => void handleSave()}
        >
          {saving ? <LoaderCircleIcon className="animate-spin" /> : null}
          保存
        </Button>
      </div>
    </div>
  )
}

/**
 * 索引状态。整页最显眼的一块，也是唯一会「替用户判断现在危不危险」的地方。
 *
 * 三态各自说三件不同的事，别合并：
 * - `fresh`：库里能证明一致 —— 可以放心检索，改动是安全的；
 * - `stale`：库里已经和配置分叉 —— 现在检索出来的是噪声，必须重灌；
 * - `unknown`：核对不了（没有数据库）—— 既不绿也不红，不说「一致」。
 */
function IndexStatusBlock({ data }: { data: RagSettingsResponse }) {
  const { index } = data

  if (index.state === "fresh") {
    return (
      <div className="flex min-w-0 items-start gap-2">
        <span className="mt-1.5 shrink-0">
          <StatusDot state="ok" label="索引与配置一致" />
        </span>
        <SettingsNote tone="success">
          库里 {index.documents} 份文档都是用{" "}
          <code className="font-mono text-[11px]">{data.embedding_model}</code>{" "}
          算的，与当前配置一致。
        </SettingsNote>
      </div>
    )
  }

  if (index.state === "stale") {
    return (
      <div className="flex min-w-0 items-start gap-2">
        <span className="mt-1.5 shrink-0">
          <StatusDot state="missing" label="索引与配置不一致" />
        </span>
        <SettingsNote tone="warning">
          库里 {index.documents} 份文档里有旧模型算的向量（
          {index.models.join("、")}），与当前的{" "}
          <code className="font-mono text-[11px]">{data.embedding_model}</code>{" "}
          不一致。检索排序会变成噪声，需要重灌全部向量才能恢复。重建：
          <code className="font-mono text-[11px]">
            python scripts/index_corpus.py --reset-index
          </code>
        </SettingsNote>
      </div>
    )
  }

  return (
    <div className="flex min-w-0 items-start gap-2">
      <span className="mt-1.5 shrink-0">
        <StatusDot state="unknown" />
      </span>
      <SettingsNote>
        数据库未连接，无法核对库里向量的来源 —— 这一页的配置照样可以改，但
        「改了之后排序会不会变噪声」在这里判断不了。
      </SettingsNote>
    </div>
  )
}

/** 被 `data/rag.json` 覆盖的行的标记 + 单字段恢复。 */
function StaleOverride({
  busy,
  onRestore,
}: {
  busy: boolean
  onRestore: () => void
}) {
  return (
    <>
      <span
        className="inline-flex h-5 shrink-0 items-center rounded-full bg-foreground/[0.06] px-2 text-[11px] leading-none text-muted-foreground"
        title="这个字段被 data/rag.json 覆盖，不再跟随 .env"
      >
        已覆盖
      </span>
      <Button
        type="button"
        variant="ghost"
        size="xs"
        className="shrink-0 px-1.5 text-[11px] text-muted-foreground"
        disabled={busy}
        onClick={onRestore}
        title="清掉这条覆盖，回落到 .env"
      >
        <RotateCcwIcon />
        恢复默认
      </Button>
    </>
  )
}

/**
 * 「获取可用模型」的结果 —— 只对这一次点击有意义，所以由行自己持。
 *
 * 注意它列的是该服务上的**全部**模型：LM Studio 的 `/v1/models` 没有类型
 * 字段，embedding / reranker / chat 混在一起。界面只能让用户自己挑，不能假装
 * 能替他筛。
 */
function CandidateList({
  discovery,
  onPick,
  disabled,
}: {
  discovery: Discovery
  onPick: (model: string) => void
  disabled?: boolean
}) {
  const [expanded, setExpanded] = useState(false)

  if (discovery.phase === "idle") {
    return null
  }

  if (discovery.phase === "loading") {
    return (
      <p className="text-[11px] leading-relaxed text-muted-foreground">
        正在向上游询问模型…
      </p>
    )
  }

  if (discovery.phase === "failed") {
    return <SettingsNote tone="warning">{discovery.message}</SettingsNote>
  }

  const { models } = discovery
  const visible = expanded ? models : models.slice(0, CHIPS_BEFORE_FOLD)
  const hidden = models.length - visible.length

  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <p className="text-[11px] leading-relaxed text-muted-foreground">
        上游返回 {models.length} 个模型（不区分 embedding / rerank / chat），
        点一个填进去：
      </p>
      <div className="flex flex-wrap gap-1">
        {visible.map((model) => (
          <button
            key={model}
            type="button"
            disabled={disabled}
            onClick={() => {
              onPick(model)
            }}
            title={model}
            className="max-w-full truncate rounded-full bg-foreground/[0.06] px-2 py-0.5 font-mono text-[11px] text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.10] hover:text-foreground disabled:opacity-50 motion-reduce:transition-none"
          >
            {model}
          </button>
        ))}
      </div>

      {/* 折叠只切换上面 chips 的数量，所以一个普通按钮就够 —— 用 Collapsible
          会多出一个什么都不放的内容区。 */}
      {models.length > CHIPS_BEFORE_FOLD ? (
        <button
          type="button"
          onClick={() => {
            setExpanded((current) => !current)
          }}
          className="w-fit rounded-full px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.04] hover:text-foreground motion-reduce:transition-none"
        >
          {expanded ? "收起" : `还有 ${hidden} 个…`}
        </button>
      ) : null}
    </div>
  )
}

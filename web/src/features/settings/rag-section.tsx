/** 「向量与精排」分区：最显眼的是索引状态（`fresh` 可放心检索 / `stale` 已与配置分叉、检索是噪声 / `unknown` 核对不了，不是错误态）；控件只改本地 draft，点保存前不写入任何东西。 */

import { useState } from "react"
import {
  DownloadIcon,
  LoaderCircleIcon,
  RefreshCwIcon,
  RotateCcwIcon,
} from "lucide-react"
import { toast } from "sonner"

import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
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
  type RagReindexStatus,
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

/** 上游 `/v1/models` 不带类型，只能按名字挑：先把 `embed` / `rerank` 这类明显的挑出来，其余折到「全部」里。 */
function matchesModelKind(kind: "embedding" | "rerank", model: string): boolean {
  const name = model.toLowerCase()
  return kind === "embedding"
    ? name.includes("embed")
    : name.includes("rerank")
}

/** 表单草稿：`rerank_candidates` 存字符串，空串是「用户正在重打」的合法中间态，不能用哨兵值表示空。 */
type Draft = {
  embedding_model: string
  rerank_model: string
  rerank_candidates: string
  rerank_enabled: boolean
}

function draftFrom(data: RagSettingsResponse): Draft {
  return {
    embedding_model: data.embedding_model,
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
    a.embedding_model.trim() === b.embedding_model.trim() &&
    a.rerank_model.trim() === b.rerank_model.trim() &&
    parseCandidates(a.rerank_candidates) ===
      parseCandidates(b.rerank_candidates) &&
    a.rerank_enabled === b.rerank_enabled
  )
}

/** 只提交变了的字段：字段缺省 = 不改，`null` = 清掉覆盖回落到 `.env`，所以清空模型名要传 `null` 而不是空串。 */
function buildPatch(draft: Draft, data: RagSettingsResponse): RagSettingsInput {
  const base = draftFrom(data)
  const patch: RagSettingsInput = {}

  const embeddingModel = draft.embedding_model.trim()
  if (embeddingModel !== base.embedding_model.trim()) {
    patch.embedding_model = embeddingModel === "" ? null : embeddingModel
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

/** 一次「获取可用模型」的结果。不进任何 hook 的 state，只对这次点击有意义。 */
type Discovery =
  | { phase: "idle" }
  | { phase: "loading" }
  | { phase: "ready"; models: string[] }
  | { phase: "failed"; message: string }

export function RagSection() {
  const {
    state,
    refresh,
    save,
    clear,
    reindex,
    reindexBusy,
    startReindex,
    cancelReindex,
  } = useRagSettings()
  const { openSettings } = useAppState()

  if (state.phase === "loading") {
    return (
      <div className="flex min-w-0 flex-col gap-6">
        <SettingsPageHeader title="向量与精排" />
        <StateLoading rows={4} />
      </div>
    )
  }

  if (state.phase === "error") {
    return (
      <div className="flex min-w-0 flex-col gap-6">
        <SettingsPageHeader title="向量与精排" />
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
      data={state.data}
      save={save}
      clear={clear}
      reindex={reindex}
      reindexBusy={reindexBusy}
      startReindex={startReindex}
      cancelReindex={cancelReindex}
    />
  )
}

function RagEditor({
  data,
  save,
  clear,
  reindex,
  reindexBusy,
  startReindex,
  cancelReindex,
}: {
  data: RagSettingsResponse
  save: (input: RagSettingsInput) => Promise<RagSettingsResponse>
  clear: () => Promise<RagSettingsResponse>
  reindex: RagReindexStatus | null
  reindexBusy: boolean
  startReindex: () => Promise<RagReindexStatus>
  cancelReindex: () => Promise<RagReindexStatus>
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
    setDiscovery({ phase: "loading" })
    try {
      const result = await discoverRagModels()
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

/** 保存成功后同时换掉本地草稿：服务端可能规范化了模型名，否则会立刻显示成「未保存」。 */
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

/** 恢复单个字段的默认值：只把这个字段传 `null`，不用 `clear()` 全清，免得抹掉别的还没还原的覆盖。 */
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

  async function handleReindex() {
    setError(null)
    try {
      await startReindex()
      toast.success("已开始重灌，进度显示在按钮上")
    } catch (err: unknown) {
      setError(messageOf(err))
    }
  }

  async function handleCancelReindex() {
    setError(null)
    try {
      await cancelReindex()
      toast.success("已请求停止；当前这篇算完后会停")
    } catch (err: unknown) {
      setError(messageOf(err))
    }
  }

  const reindexRunning = reindex?.state === "running"

  return (
    <div className="flex min-w-0 flex-col">
      <SettingsStack>
        <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <SettingsPageHeader title="向量与精排" />
            {data.overridden.length > 0 ? (
              <span
                className="inline-flex shrink-0 items-center rounded-full bg-foreground/[0.06] px-2 py-0.5 text-[11px] leading-none text-muted-foreground"
                title={`被 data/rag.json 覆盖的字段：${data.overridden.join("、")}`}
              >
                {data.overridden.length} 项来自 data/rag.json
              </span>
            ) : null}
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            {data.overridden.length > 0 ? (
              <Button
                variant="ghost"
                size="sm"
                className="text-muted-foreground"
                disabled={saving}
                onClick={() => void handleClearAll()}
                title="清掉 data/rag.json 里的全部覆盖，整份回落到 .env"
              >
                <RotateCcwIcon />
                恢复默认
              </Button>
            ) : null}
            {reindexRunning ? (
              <Button
                variant="ghost"
                size="sm"
                className="text-muted-foreground"
                disabled={reindexBusy}
                onClick={() => void handleCancelReindex()}
              >
                停止
              </Button>
            ) : null}
            <Button
              variant="ghost"
              size="sm"
              className="text-muted-foreground"
              disabled={reindexBusy || reindexRunning}
              onClick={() => void handleReindex()}
              title="按当前向量模型重算全部文档；单篇失败不中断"
            >
              {reindexRunning ? (
                <LoaderCircleIcon className="animate-spin" />
              ) : (
                <RefreshCwIcon />
              )}
              {reindexLabel(reindex)}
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

        <SettingsGroup title="索引">
          <div className="flex min-w-0 flex-col gap-1.5 py-3">
            <IndexStatusBlock data={data} />
            {reindex && reindex.state !== "idle" ? (
              <div className="pl-3.5">
                <ReindexNote reindex={reindex} />
              </div>
            ) : null}
          </div>
        </SettingsGroup>

        <SettingsGroup title="辅助模型">
          <SettingsRow label="向量模型" align="start">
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
                kind="embedding"
                onPick={(model) => {
                  update({ embedding_model: model })
                }}
              />
            </div>
          </SettingsRow>

          <SettingsRow label="维度" description="表结构固定，换维度要迁移并重灌。">
            <span className="font-mono text-[13px] tabular-nums">
              {data.dim} 维
            </span>
          </SettingsRow>
          <SettingsRow label="启用精排">
            <Switch
              checked={draft.rerank_enabled}
              onCheckedChange={(checked) => {
                update({ rerank_enabled: checked })
              }}
              aria-label="启用精排"
            />
          </SettingsRow>

          <SettingsRow
            label="精排模型"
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
                kind="rerank"
                onPick={(model) => {
                  update({ rerank_model: model })
                }}
                disabled={!draft.rerank_enabled}
              />
            </div>
          </SettingsRow>

          <SettingsRow
            label="候选条数"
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
    </div>
  )
}

/** 索引状态三态：`fresh` 可放心检索、`stale` 已与配置分叉、`unknown` 核对不了（没有数据库），不合并也不说「一致」。 */
function IndexStatusBlock({ data }: { data: RagSettingsResponse }) {
  const { index } = data

  if (index.state === "fresh") {
    return (
      <div className="flex min-w-0 items-start gap-2">
        <span className="mt-1.5 flex w-1.5 shrink-0 justify-center">
          <StatusDot state="ok" label="索引与配置一致" />
        </span>
        <SettingsNote tone="success">
          索引与配置一致（{index.documents} 份文档）
        </SettingsNote>
      </div>
    )
  }

  if (index.state === "stale") {
    return (
      <div className="flex min-w-0 items-start gap-2">
        <span className="mt-1.5 flex w-1.5 shrink-0 justify-center">
          <StatusDot state="missing" label="索引与配置不一致" />
        </span>
        <SettingsNote tone="warning">
          库里 {index.documents} 份文档用的是{" "}
          {index.models.join("、")}，与当前的{" "}
          <code className="font-mono text-[11px]">{data.embedding_model}</code>{" "}
          不一致，排序会变成噪声。点右上角「重灌索引」即可重算。
        </SettingsNote>
      </div>
    )
  }

  return (
    <div className="flex min-w-0 items-start gap-2">
      <span className="mt-1.5 flex w-1.5 shrink-0 justify-center">
        <StatusDot state="unknown" />
      </span>
      <SettingsNote>数据库未连接，无法核对向量来源。</SettingsNote>
    </div>
  )
}

/** 按钮文案：把「跑到哪了」直接写在按钮上，不用再找状态行。 */
function reindexLabel(status: RagReindexStatus | null): string {
  if (!status || status.state === "idle") {
    return "重灌索引"
  }
  if (status.state === "running") {
    return `重灌中 ${status.done}/${status.documents}`
  }
  if (status.state === "done") {
    return "重灌完成"
  }
  if (status.state === "cancelled") {
    return "已停止"
  }
  return "重灌失败"
}

/** 重灌状态一行：跑动时给进度，结束时给统计与失败原因（单篇失败不中断整轮）。 */
function ReindexNote({ reindex }: { reindex: RagReindexStatus }) {
  if (reindex.state === "running") {
    return (
      <SettingsNote>
        正在重灌：{reindex.done}/{reindex.documents} 篇，已重算{" "}
        {reindex.embedded} 片
        {reindex.cancelling ? "；当前这篇算完就停" : ""}
      </SettingsNote>
    )
  }
  if (reindex.state === "failed") {
    return <SettingsNote tone="warning">重灌失败：{reindex.error}</SettingsNote>
  }
  if (reindex.state === "cancelled") {
    return (
      <SettingsNote tone="warning">
        重灌已停止：完成 {reindex.done}/{reindex.documents} 篇
      </SettingsNote>
    )
  }
  if (reindex.state === "done") {
    return (
      <SettingsNote tone={reindex.failed.length > 0 ? "warning" : "success"}>
        重灌完成：{reindex.documents} 篇 / {reindex.chunks} 片
        {reindex.failed.length > 0
          ? `；${reindex.failed.length} 篇失败（${reindex.failed[0][0]}：${reindex.failed[0][1]}）`
          : ""}
      </SettingsNote>
    )
  }
  return null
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

/** 「获取可用模型」的结果只对这一次点击有意义，由行自己持；上游没有模型类型，先按名字挑出匹配项，其余折到「全部」里。 */
function CandidateList({
  discovery,
  kind,
  onPick,
  disabled,
}: {
  discovery: Discovery
  kind: "embedding" | "rerank"
  onPick: (model: string) => void
  disabled?: boolean
}) {
  const [expanded, setExpanded] = useState(false)
  const [showAll, setShowAll] = useState(false)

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
  const matched = models.filter((model) => matchesModelKind(kind, model))
  const rest = models.filter((model) => !matchesModelKind(kind, model))
  const pool = showAll || matched.length === 0 ? models : matched
  const visible = expanded ? pool : pool.slice(0, CHIPS_BEFORE_FOLD)
  const hidden = pool.length - visible.length
  const kindLabel = kind === "embedding" ? "向量模型" : "精排模型"

  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <p className="text-[11px] leading-relaxed text-muted-foreground">
        {matched.length > 0 && !showAll
          ? `名称像${kindLabel}的 ${matched.length} 个（共 ${models.length} 个），点一个填入：`
          : `上游返回 ${models.length} 个，点一个填入：`}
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
      <div className="flex flex-wrap items-center gap-2">
        {pool.length > CHIPS_BEFORE_FOLD ? (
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
        {matched.length > 0 && rest.length > 0 ? (
          <button
            type="button"
            onClick={() => {
              setShowAll((current) => !current)
            }}
            className="w-fit rounded-full px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.04] hover:text-foreground motion-reduce:transition-none"
          >
            {showAll ? `只看匹配的 ${matched.length} 个` : `显示全部 ${models.length} 个`}
          </button>
        ) : null}
      </div>
    </div>
  )
}

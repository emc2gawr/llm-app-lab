/**
 * ③ 问答区块：带强制引用的 RAG 答案。
 *
 * 这一块的核心不是"显示答案"，而是**把三种拒答与两种元信息显性化**：
 *
 * | 字段 | 含义 | 视觉 |
 * |---|---|---|
 * | `abstained` | 低置信，**根本没调模型**（provider="none"、tokens=0、citations=[]） | 中性提示 + 原因 |
 * | `uncited`   | 答了，但正文一个有效引用都没有 | 警告条 |
 * | `no_evidence` | 模型自陈「资料不足」，但答案与引用仍然保留 | 警告条 |
 *
 * 三者可以同时为真（实测就出现过 `uncited && no_evidence`），所以这里用
 * 一组可叠加的提示条，而不是三选一的分支。
 *
 * ## 2026-11-15：composer + 平铺引用
 *
 * - **输入是一块 composer**（设计稿同款）：`rounded-2xl` 细边框的一张纸，
 *   上半是输入文字，下半是工具行（top-k / 精排 / 模型 / 发送）。原来输入框、
 *   参数栏、提交按钮各占一行，像三行表单；composer 把"我在问什么"和
 *   "按什么参数问"收进同一个盒子 —— 它们是同一次提交的两半。
 * - **引用行是平铺行**（`divide-y` + 上下 `border-y`），不是卡片。理由和
 *   检索结果一样：引用要按编号一条条读下来，卡片会把它们切碎。
 *
 * 生成中的等待态、三种拒答提示、成本元信息全部原样保留 —— 它们是这一页
 * 的取证材料，去掉等于把"这个答案凭什么可信"藏起来。
 */

import { useState } from "react"
import {
  ArrowUpIcon,
  CircleSlashIcon,
  MessageCircleIcon,
  PlusIcon,
  SearchIcon,
  TriangleAlertIcon,
} from "lucide-react"

import { ModelPicker } from "@/features/chat/model-picker"
import type { ModelCatalogState } from "@/features/chat/use-model-catalog"
import { RagParamsBar } from "@/features/rag/rag-params"
import { ASK_SAMPLES } from "@/features/rag/ask-samples"
import { modeLabel } from "@/features/rag/rag-labels"
import { ShimmerLabel, mono } from "@/components/assistant-ui/elements/surfaces"
import { StateEmpty, StateError, StateLoading } from "@/components/state"
import { Alert, AlertAction, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Textarea } from "@/components/ui/textarea"
import type { AskResponse, Citation, SearchMode } from "@/lib/api"
import { useAppState } from "@/lib/app-state"
import { formatInt, formatMs, formatUsd } from "@/lib/format"
import { RerankNote } from "@/features/rag/search-hits"
import { SimilarityBar } from "@/features/rag/rag-badges"
import { useAsk } from "@/features/rag/use-rag"
import type { RagParams } from "@/features/rag/use-rag"
import { cn } from "cn"

/** 次级小药丸（示例、展开原文、同页上下文、新会话）。 */
const quietPill =
  "inline-flex h-6 shrink-0 items-center gap-1 rounded-full px-2 text-[11px] font-medium text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.06] hover:text-foreground motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-50"

/** composer 里的输入：剥掉 textarea 自己的底色/边框/圆角/聚焦环。 */
const bareComposerInput =
  "min-h-0 resize-none overflow-y-auto border-0 bg-transparent px-2 py-1.5 text-[13.5px] leading-relaxed text-foreground shadow-none placeholder:text-muted-foreground/60 hover:bg-transparent focus-visible:bg-transparent focus-visible:ring-0 md:text-[13.5px] dark:bg-transparent dark:hover:bg-transparent dark:focus-visible:bg-transparent"

/** 发送键：实心前景色圆键，一眼是"这一页唯一的主动作"。 */
const sendButton =
  "grid size-7 shrink-0 place-items-center rounded-full bg-foreground text-background transition-[opacity,scale] duration-200 hover:opacity-90 active:scale-[0.96] disabled:pointer-events-none disabled:opacity-40 motion-reduce:transition-none"

export function AskSection({
  params,
  onParamsChange,
  ask,
  question,
  onQuestionChange,
  askModel,
  onAskModelChange,
  askModelCatalog,
  onSearchSimilar,
}: {
  params: RagParams
  onParamsChange: (next: RagParams) => void
  /**
   * 问答实例由 `RagWorkspaceProvider` 持有，不在这里 `useAsk()`：
   * 「同页上下文」会跳到检索页，实例若挂在本组件里，切走就被卸载，
   * 答案、轮次、`session_id` 全丢，回来还得重开一轮会话。
   */
  ask: ReturnType<typeof useAsk>
  question: string
  onQuestionChange: (next: string) => void
  /**
   * 生成段用的模型（空串 = 后端默认部署）。
   *
   * 只能选「用哪个模型写字」，不能选 embedding 模型 —— 库里的向量是入库时
   * 那个模型算的，请求时换模型会让 query 与库里的向量不在同一个空间，
   * 余弦距离照样给数、照样 200，但排序是噪声。见 `GET /v1/index-info`。
   */
  askModel: string
  onAskModelChange: (next: string) => void
  /** 模型目录三态（加载中要禁用选择器）。 */
  askModelCatalog: ModelCatalogState
  /** 「同页上下文」：切到检索页，用该片段再查一次。 */
  onSearchSimilar: (query: string, mode: SearchMode) => void
}) {
  const { openSettings } = useAppState()
  const { state, run, resetSession } = ask
  const setQuestion = onQuestionChange

  const loading = state.phase === "loading"
  const canSubmit = question.trim().length > 0 && !loading
  // 轮次直接读后端返回的 `turn_index`（0 起），显示时 +1。
  // 自己维护一个计数器会跟后端不一致：拒答、寒暄都可能不推进轮次。
  const turnLabel =
    state.phase === "ready" ? formatInt(state.data.turn_index + 1) : null

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault()
    if (canSubmit) {
      void run(question, params, askModel)
    }
  }

  function submitByShortcut() {
    if (canSubmit) {
      void run(question, params, askModel)
    }
  }

  return (
    <div className="flex flex-col gap-6">
      {/* 这一页没有 Panel：新会话与轮次放在一行小字里，而不是挂在卡片标题栏上。 */}
      <div className="flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-1.5 text-[11px] text-muted-foreground">
          {/* 「第 N 轮」是一个整体，用等宽且不加 gap —— 拆成三个带 gap
              的 span 会读成「第 1 轮」三个散字。 */}
          {turnLabel ? (
            <span className="shrink-0 font-mono whitespace-nowrap">
              第 <span className="tabular-nums text-foreground/70">{turnLabel}</span> 轮
              <span className="ml-1.5 text-border">·</span>
            </span>
          ) : null}
          <span className="min-w-0 truncate">
            答案由库内原文支撑，引用可回溯到页
          </span>
        </div>
        <button
          type="button"
          className={quietPill}
          onClick={resetSession}
          disabled={loading}
        >
          <PlusIcon className="size-3" />
          新会话
        </button>
      </div>

      <form onSubmit={handleSubmit} className="flex flex-col gap-2">
        {/* composer：一张纸，上半输入、下半工具行。 */}
        <div className="rounded-2xl border border-border/60 bg-background p-2 transition-colors duration-200 focus-within:border-foreground/20 dark:bg-popover">
          <Textarea
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            placeholder="输入问题，⌘/Ctrl + Enter 发送"
            rows={2}
            maxLength={500}
            disabled={loading}
            aria-label="提问"
            className={cn(bareComposerInput, "max-h-40")}
            onKeyDown={(event) => {
              if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                event.preventDefault()
                submitByShortcut()
              }
            }}
          />

          <div className="mt-1 flex flex-wrap items-center gap-1">
            <RagParamsBar
              value={params}
              onChange={onParamsChange}
              disabled={loading}
            />
            <div className="ml-auto flex items-center gap-1">
              <ModelPicker
                catalog={askModelCatalog}
                selected={askModel}
                onSelect={onAskModelChange}
                label="选择回答模型"
                className="w-40"
              />
              <button
                type="submit"
                disabled={!canSubmit}
                aria-label={loading ? "生成中" : "提问"}
                title={loading ? "生成中" : "提问"}
                className={sendButton}
              >
                <ArrowUpIcon className="size-4" />
              </button>
            </div>
          </div>
        </div>

        {/* 示例：给了四个现成的问题，省掉"这能问什么"的犹豫。
            必须显式写 type="button" —— 这个按钮在 <form> 里，默认 type 是
            submit，点示例会顺手拿旧问题提交一次，白白多花一轮后端调用
            （实测就是这么把首轮变成第 2 轮的）。 */}
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[11px] text-muted-foreground">示例</span>
          {ASK_SAMPLES.map((sample) => (
            <button
              key={sample.label}
              type="button"
              disabled={loading}
              onClick={() => setQuestion(sample.question)}
              className={quietPill}
            >
              {sample.label}
            </button>
          ))}
        </div>
      </form>

      {/* 生成中的等待态：一行文字在流动 + 三行骨架。
          `ShimmerLabel` 是这套 UI 里"正在生成"的唯一合法表达（蓝色只给
          流式文本，不该拿来当通用加载色）。 */}
      {loading ? (
        <div className="flex flex-col gap-3" aria-busy="true">
          <ShimmerLabel className="relative inline-block w-fit text-[11px] text-muted-foreground">
            正在生成回答…
          </ShimmerLabel>
          <StateLoading rows={3} rowClassName="h-16" />
        </div>
      ) : null}

      {state.phase === "error" ? (
        <StateError
          error={state.error}
          onRetry={() => void run(question, params, askModel)}
          onOpenToken={() => openSettings("token")}
        />
      ) : null}

      {state.phase === "ready" ? (
        <AnswerView data={state.data} onSearchSimilar={onSearchSimilar} />
      ) : null}

      {state.phase === "idle" ? (
        <StateEmpty
          icon={<MessageCircleIcon />}
          title="输入问题开始提问"
          description="回答会附上原文引用。"
        />
      ) : null}
    </div>
  )
}

// ---------------------------------------------------------------------------
// 答案本体
// ---------------------------------------------------------------------------

function AnswerView({
  data,
  onSearchSimilar,
}: {
  data: AskResponse
  onSearchSimilar: (query: string, mode: SearchMode) => void
}) {
  return (
    <div className="flex flex-col gap-3 duration-200 ease-[cubic-bezier(0.32,0.72,0,1)] motion-safe:animate-in motion-safe:fade-in motion-reduce:animate-none">
      <AnswerSignals data={data} />

      {/* 参考答案的排版：13.5px、行高 1.8、前景色降到 90% —— 比正文略松，
          因为答案段落更长；降一点对比度让它读起来不像"标题"。 */}
      <p className="max-h-80 overflow-auto whitespace-pre-wrap break-words text-[13.5px] leading-[1.8] text-foreground/90">
        {data.answer}
      </p>

      {data.rewritten_question ? (
        <div className="flex min-w-0 items-baseline gap-1.5 font-mono text-[11px] text-muted-foreground">
          <span className="shrink-0">实际检索：</span>
          <span className="truncate" title={data.rewritten_question}>
            {data.rewritten_question}
          </span>
        </div>
      ) : null}

      {data.citations.length > 0 ? (
        <div className="mt-1 flex flex-col">
          {/* 引用标签用等宽大写：它是一条"分组标题"，不是一句正文。 */}
          <p className="mb-1 font-mono text-[11px] tracking-tight text-muted-foreground uppercase">
            引用 {formatInt(data.citations.length)} 条
          </p>
          {/* 引用是一条一条的证据，不是一组卡片：上下 `border-y` 框住整组，
              内部 `divide-y` 分开每一条。 */}
          <div className="flex flex-col divide-y divide-border/60 border-y border-border/60">
            {data.citations.map((citation) => (
              <CitationRow
                key={citation.chunk_id}
                citation={citation}
                onSearchSimilar={onSearchSimilar}
                mode={data.mode}
              />
            ))}
          </div>
        </div>
      ) : null}

      <AnswerMeta data={data} />
    </div>
  )
}

/**
 * 三种拒答语义 + 无效引用。
 *
 * 顺序按"严重程度"排：拒答（没花钱、没答案）在最上，
 * 然后是"答了但没依据"，最后是"引用编号越界"。
 * 每条只说一句人话，不解释后端是什么。
 */
function AnswerSignals({ data }: { data: AskResponse }) {
  return (
    <div className="flex flex-col gap-2">
      {data.abstained ? (
        <Alert>
          <CircleSlashIcon />
          <AlertTitle>知识库里没有足够依据</AlertTitle>
          <AlertDescription title={data.reason ?? undefined}>
            没有检索到相关内容，换一个问法可能更好。
          </AlertDescription>
        </Alert>
      ) : null}

      {data.no_evidence ? (
        <Alert>
          <TriangleAlertIcon />
          <AlertTitle>依据不足</AlertTitle>
          <AlertDescription>回答中没有引用到足够的内容。</AlertDescription>
        </Alert>
      ) : null}

      {data.uncited && !data.abstained ? (
        <Alert>
          <TriangleAlertIcon />
          <AlertTitle>没有引用来源</AlertTitle>
          <AlertDescription>这条回答没有引用任何原文。</AlertDescription>
        </Alert>
      ) : null}

      {data.invalid_citations.length > 0 ? (
        <Alert variant="destructive">
          <TriangleAlertIcon />
          <AlertTitle>引用了不存在的内容</AlertTitle>
          <AlertDescription>
            <span className="font-mono">
              {data.invalid_citations.map((index) => `[${index}]`).join(" ")}
            </span>
          </AlertDescription>
          <AlertAction>
            <Badge variant="destructive">{data.invalid_citations.length}</Badge>
          </AlertAction>
        </Alert>
      ) : null}

      {data.intent === "chat" ? (
        <Alert>
          <MessageCircleIcon />
          <AlertTitle>闲聊</AlertTitle>
          <AlertDescription>这条回答没有检索知识库。</AlertDescription>
        </Alert>
      ) : null}
    </div>
  )
}

/** 可复盘的元信息：成本、耗时、会话轮次、模型来源。 */
function AnswerMeta({ data }: { data: AskResponse }) {
  const items: Array<{ label: string; value: string; mono?: boolean }> = [
    { label: "耗时", value: formatMs(data.took_ms) },
    { label: "模式", value: modeLabel(data.mode) },
    // 三段模型分开显示：检索用的 embedding、精排、生成是三件事，合成
    // 一个「模型」字段就再也分不清「这个答案是谁写的」和「这段文字是拿谁
    // 算出来的向量检索到的」。
    {
      label: "索引",
      value:
        data.mode === "bm25"
          ? "未向量化（纯关键词）"
          : (data.embedding_model ?? "未回传"),
      mono: data.mode !== "bm25",
    },
    {
      label: "精排",
      value: data.rerank
        ? data.rerank.applied
          ? (data.rerank.model ?? "已生效")
          : "未生效"
        : "关闭",
      mono: Boolean(data.rerank?.applied && data.rerank.model),
    },
    {
      label: "生成",
      value: `${data.provider} / ${data.model}`,
      mono: true,
    },
    { label: "输入 token", value: formatInt(data.usage.prompt_tokens) },
    { label: "输出 token", value: formatInt(data.usage.completion_tokens) },
    { label: "总 token", value: formatInt(data.usage.total_tokens) },
    { label: "成本", value: formatUsd(data.usage.cost_usd) },
    // 后端 `turn_index` 从 0 开始，而面板标题的「第 N 轮」是 1 起的。
    // 两处都用 1 起，否则同一次回答会同时出现「第 4 轮」和「轮次 3」。
    { label: "轮次", value: formatInt(data.turn_index + 1) },
  ]

  return (
    <div className="flex flex-col gap-1.5 border-border/60 border-t pt-2.5">
      <dl className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted-foreground">
        {items.map((item) => (
          <div key={item.label} className="flex items-baseline gap-1">
            <dt>{item.label}</dt>
            <dd
              className={
                item.mono ? `${mono} text-foreground/70` : "tabular-nums text-foreground/70"
              }
            >
              {item.value}
            </dd>
          </div>
        ))}
      </dl>
      <RerankNote rerank={data.rerank} />
    </div>
  )
}

/**
 * 一条引用 = 一条证据行。
 *
 * 结构照设计稿：左边序号块、中间截断的原文 + `文件 · 页 · 小节` 的等宽元信息、
 * 右侧一个指向原文的箭头。「查看同页上下文」的动作仍然保留在行下方 ——
 * 那是旧页面的交互（`page.py:76` 的 hint），也是"从引用回原文"的唯一路径。
 * 这里用 `section || 前 60 字` 当查询词，与旧页面一致。
 */
function CitationRow({
  citation,
  onSearchSimilar,
  mode,
}: {
  citation: Citation
  onSearchSimilar: (query: string, mode: SearchMode) => void
  mode: SearchMode
}) {
  const [expanded, setExpanded] = useState(false)
  const query = citation.section ?? citation.quote.slice(0, 60)

  return (
    <div className="flex flex-col gap-1 px-1 py-2.5 transition-colors duration-200 hover:bg-foreground/[0.03] motion-reduce:transition-none">
      <div className="flex items-start gap-3">
        <span className="mt-0.5 shrink-0 rounded-md bg-foreground/[0.06] px-1.5 py-0.5 font-mono text-[10.5px] tabular-nums text-muted-foreground">
          {citation.index}
        </span>

        <div className="min-w-0 flex-1">
          <p
            className={cn(
              "text-[13px] leading-relaxed",
              expanded
                ? "whitespace-pre-wrap break-words text-foreground/90"
                : "truncate"
            )}
            title={citation.quote}
          >
            {expanded
              ? citation.quote
              : collapseWhitespace(citation.quote)}
          </p>
          <p className="mt-1 flex min-w-0 flex-wrap items-center gap-x-1.5 font-mono text-[11px] text-muted-foreground">
            <span className="min-w-0 truncate" title={citation.filename}>
              {citation.filename}
            </span>
            <span className="shrink-0 tabular-nums">
              · 第 {formatInt(citation.page)} 页
            </span>
            {citation.section ? (
              <span className="min-w-0 truncate" title={citation.section}>
                · {citation.section}
              </span>
            ) : null}
            <SimilarityBar distance={citation.distance} className="shrink-0" />
          </p>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-1 pl-9">
        {citation.quote.length > 160 ? (
          <button
            type="button"
            className={quietPill}
            onClick={() => setExpanded((value) => !value)}
          >
            {expanded ? "收起" : "展开原文"}
          </button>
        ) : null}
        <button
          type="button"
          className={quietPill}
          onClick={() => onSearchSimilar(query, mode)}
        >
          <SearchIcon className="size-3" />
          同页上下文
        </button>
      </div>
    </div>
  )
}

/** PDF 抽出来的文本带硬换行，压成单行才适合做单行截断。 */
function collapseWhitespace(text: string): string {
  return text.replace(/\s+/g, " ").trim()
}

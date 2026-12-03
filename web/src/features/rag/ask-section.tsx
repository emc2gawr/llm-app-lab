/** ① 问答区块：对话式排版 —— 问题靠右成气泡，答案与引用跟在下面，输入框贴底。 */

import { lazy, Suspense, useEffect, useRef, useState } from "react"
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
import type { AskTurn, RagParams } from "@/features/rag/use-rag"
import { cn } from "cn"

// 按需加载：MarkdownText 连着 katex，静态引入会把首包从 549 kB 抬到约 1 MB。
const MarkdownText = lazy(() =>
  import("@/features/chat/markdown-text").then((module) => ({ default: module.MarkdownText })),
)

const quietPill =
  "inline-flex h-6 shrink-0 items-center gap-1 rounded-full px-2 text-[11px] font-medium text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.06] hover:text-foreground motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-50"

const bareComposerInput =
  "min-h-0 resize-none overflow-y-auto border-0 bg-transparent px-2 py-1.5 text-[13.5px] leading-relaxed text-foreground shadow-none placeholder:text-muted-foreground/60 hover:bg-transparent focus-visible:bg-transparent focus-visible:ring-0 md:text-[13.5px] dark:bg-transparent dark:hover:bg-transparent dark:focus-visible:bg-transparent"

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
  /** 问答实例由 `RagWorkspaceProvider` 持有：跳走再回来，对话与 `session_id` 不丢。 */
  ask: ReturnType<typeof useAsk>
  question: string
  onQuestionChange: (next: string) => void
  /**
   * 生成段用的模型（空串 = 后端默认部署）。不能换 embedding 模型：会让 query 与库里的向量不在同一空间，排序变噪声。
   */
  askModel: string
  onAskModelChange: (next: string) => void
  /** 模型目录三态（加载中要禁用选择器）。 */
  askModelCatalog: ModelCatalogState
  /** 「同页上下文」：切到检索页，用该片段再查一次。 */
  onSearchSimilar: (query: string, mode: SearchMode) => void
}) {
  const { openSettings } = useAppState()
  const { turns, busy, run, resetSession } = ask
  const setQuestion = onQuestionChange
  const endRef = useRef<HTMLDivElement>(null)

  const canSubmit = question.trim().length > 0 && !busy
  // 轮次读后端 `turn_index`（0 起）；自己计数会不一致（拒答、寒暄可能不推进轮次）。
  const lastReady = [...turns].reverse().find((turn) => turn.phase === "ready")
  const turnLabel = lastReady ? formatInt(lastReady.data.turn_index + 1) : null

  // 新问题一提交就滚到底：否则用户得自己找刚发出的那条。
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end", behavior: "smooth" })
  }, [turns.length])

  function submit() {
    if (canSubmit) {
      void run(question, params, askModel)
    }
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault()
    submit()
  }

  return (
    <div className="flex flex-col gap-4">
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
        </div>
        <button
          type="button"
          className={quietPill}
          onClick={resetSession}
          disabled={busy || turns.length === 0}
        >
          <PlusIcon className="size-3" />
          新会话
        </button>
      </div>

      <div className="flex flex-col gap-7">
        {turns.length === 0 ? (
          <StateEmpty icon={<MessageCircleIcon />} title="输入问题开始提问" />
        ) : (
          turns.map((turn) => (
            <TurnView
              key={turn.id}
              turn={turn}
              onSearchSimilar={onSearchSimilar}
              onRetry={() => void run(turn.question, params, askModel)}
              onOpenToken={() => openSettings("token")}
            />
          ))
        )}
        <div ref={endRef} />
      </div>

      <form
        onSubmit={handleSubmit}
        className="sticky bottom-0 z-10 -mx-6 flex flex-col gap-2 bg-background/95 px-6 pt-3 pb-4 backdrop-blur supports-[backdrop-filter]:bg-background/85"
      >
        {/* composer：一张纸，上半输入、下半工具行。 */}
        <div className="rounded-2xl border border-border/60 bg-background p-2 transition-colors duration-200 focus-within:border-foreground/20 dark:bg-popover">
          <Textarea
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            placeholder="输入问题，⌘/Ctrl + Enter 发送"
            rows={2}
            maxLength={500}
            disabled={busy}
            aria-label="提问"
            className={cn(bareComposerInput, "max-h-40")}
            onKeyDown={(event) => {
              if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                event.preventDefault()
                submit()
              }
            }}
          />

          <div className="mt-1 flex flex-wrap items-center gap-1">
            <RagParamsBar value={params} onChange={onParamsChange} disabled={busy} />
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
                aria-label={busy ? "生成中" : "提问"}
                title={busy ? "生成中" : "提问"}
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
              disabled={busy}
              onClick={() => setQuestion(sample.question)}
              className={quietPill}
            >
              {sample.label}
            </button>
          ))}
        </div>
      </form>
    </div>
  )
}

/** 一轮对话：问题气泡 + 这一轮的答案（加载 / 出错 / 有结果）。 */
function TurnView({
  turn,
  onSearchSimilar,
  onRetry,
  onOpenToken,
}: {
  turn: AskTurn
  onSearchSimilar: (query: string, mode: SearchMode) => void
  onRetry: () => void
  onOpenToken: () => void
}) {
  return (
    <div className="flex flex-col gap-3">
      <div className="flex justify-end">
        {/* 问题用右对齐气泡：与对话页一致，读者一眼能分清谁在说话。 */}
        <p className="max-w-[85%] rounded-2xl bg-foreground/[0.06] px-3.5 py-2 text-[13.5px] leading-[1.7] break-words whitespace-pre-wrap">
          {turn.question}
        </p>
      </div>

      {turn.phase === "loading" ? (
        <div className="flex flex-col gap-3" aria-busy="true">
          <ShimmerLabel className="relative inline-block w-fit text-[11px] text-muted-foreground">
            正在生成回答…
          </ShimmerLabel>
          <StateLoading rows={3} rowClassName="h-16" />
        </div>
      ) : null}

      {turn.phase === "error" ? (
        <StateError error={turn.error} onRetry={onRetry} onOpenToken={onOpenToken} />
      ) : null}

      {turn.phase === "ready" ? (
        <AnswerView data={turn.data} onSearchSimilar={onSearchSimilar} />
      ) : null}
    </div>
  )
}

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

      {/* 答案按 Markdown + KaTeX 渲染：物理/数学题的公式靠这个才看得懂；限高可滚动。 */}
      <div className="max-h-80 overflow-auto">
        <Suspense fallback={<p className="whitespace-pre-wrap break-words">{data.answer}</p>}>
          <MarkdownText content={data.answer} />
        </Suspense>
      </div>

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

/** 三种拒答语义 + 无效引用，按严重程度从上到下排列。 */
function AnswerSignals({ data }: { data: AskResponse }) {
  return (
    <div className="flex flex-col gap-2">
      {data.abstained ? (
        <Alert>
          <CircleSlashIcon />
          <AlertTitle>知识库里没有足够依据</AlertTitle>
          <AlertDescription title={data.reason ?? undefined}>
            换一个问法试试。
          </AlertDescription>
        </Alert>
      ) : null}

      {data.no_evidence ? (
        <Alert>
          <TriangleAlertIcon />
          <AlertTitle>依据不足</AlertTitle>
        </Alert>
      ) : null}

      {data.uncited && !data.abstained ? (
        <Alert>
          <TriangleAlertIcon />
          <AlertTitle>没有引用来源</AlertTitle>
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
    // 检索 embedding / 精排 / 生成是三件事，分开显示；合成一个字段就分不清答案是谁写的。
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
    // 后端 `turn_index` 0 起，面板标题「第 N 轮」1 起；两处统一 1 起，避免同一次回答两个说法。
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

/** 一条引用 = 一条证据行；「同页上下文」用 `section || 前 60 字` 当查询词（与旧页面一致）。 */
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

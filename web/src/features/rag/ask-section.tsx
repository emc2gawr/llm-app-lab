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
 */

import { useState } from "react"
import {
  CircleSlashIcon,
  CornerDownLeftIcon,
  MessageCircleIcon,
  PlusIcon,
  QuoteIcon,
  SearchIcon,
  TriangleAlertIcon,
} from "lucide-react"

import { ModelPicker } from "@/features/chat/model-picker"
import type { ModelCatalogState } from "@/features/chat/use-model-catalog"
import { RagParamsBar } from "@/features/rag/rag-params"
import { ASK_SAMPLES } from "@/features/rag/ask-samples"
import { modeLabel } from "@/features/rag/rag-labels"
import { Panel, PanelBody } from "@/components/panel"
import { StateEmpty, StateError, StateLoading } from "@/components/state"
import { Alert, AlertAction, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import type { AskResponse, Citation, SearchMode } from "@/lib/api"
import { useAppState } from "@/lib/app-state"
import { formatInt, formatMs, formatUsd } from "@/lib/format"
import { RerankNote } from "@/features/rag/search-hits"
import { SimilarityBar } from "@/features/rag/rag-badges"
import { useAsk } from "@/features/rag/use-rag"
import type { RagParams } from "@/features/rag/use-rag"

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
  const { setSettingsOpen } = useAppState()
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

  return (
    <Panel
      actions={
        <div className="flex items-center gap-1.5">
          {turnLabel ? (
            <Badge variant="outline" className="font-mono text-xs">
              第 {turnLabel} 轮
            </Badge>
          ) : null}
          <Button variant="ghost" size="sm" onClick={resetSession} disabled={loading}>
            <PlusIcon />
            新会话
          </Button>
        </div>
      }
    >
      <PanelBody>
        <RagParamsBar
          value={params}
          onChange={onParamsChange}
          disabled={loading}
          modelSlot={
            <ModelPicker
              catalog={askModelCatalog}
              selected={askModel}
              onSelect={onAskModelChange}
              label="选择回答模型"
              className="w-44"
            />
          }
        />

        <form onSubmit={handleSubmit} className="flex flex-col gap-2">
          <Textarea
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            placeholder="输入问题，⌘/Ctrl + Enter 发送"
            rows={2}
            maxLength={500}
            disabled={loading}
            aria-label="提问"
            onKeyDown={(event) => {
              if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                event.preventDefault()
                if (canSubmit) {
                  void run(question, params)
                }
              }
            }}
          />
          <div className="flex flex-wrap items-center gap-2">
            <Button type="submit" size="sm" disabled={!canSubmit}>
              <CornerDownLeftIcon />
              {loading ? "生成中" : "提问"}
            </Button>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-muted-foreground text-xs">示例</span>
            {ASK_SAMPLES.map((sample) => (
              <Button
                key={sample.label}
                // 必须显式写 type="button"：这个按钮在 <form> 里，
                // 默认 type 是 submit —— 点示例会顺手拿旧问题提交一次，
                // 白白多花一轮后端调用（实测就是这么把首轮变成第 2 轮的）。
                type="button"
                variant="outline"
                size="xs"
                disabled={loading}
                onClick={() => setQuestion(sample.question)}
              >
                {sample.label}
              </Button>
            ))}
          </div>
        </form>

        {loading ? <StateLoading rows={3} rowClassName="h-16" /> : null}

        {state.phase === "error" ? (
          <StateError
            error={state.error}
            onRetry={() => void run(question, params, askModel)}
            onOpenToken={() => setSettingsOpen(true)}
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
      </PanelBody>
    </Panel>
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
    <div className="flex flex-col gap-3 duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] motion-safe:animate-in motion-safe:fade-in">
      <AnswerSignals data={data} />

      <div className="flex flex-col gap-1.5">
        <div className="text-muted-foreground text-xs">答案</div>
        <p className="max-h-80 overflow-auto whitespace-pre-wrap break-words text-sm leading-relaxed">
          {data.answer}
        </p>
      </div>

      {data.rewritten_question ? (
        <div className="flex min-w-0 items-baseline gap-1.5 text-xs">
          <span className="shrink-0 text-muted-foreground">实际检索：</span>
          <span className="truncate">{data.rewritten_question}</span>
        </div>
      ) : null}

      {data.citations.length > 0 ? (
        <div className="flex flex-col gap-2">
          <div className="flex items-center gap-1.5 text-muted-foreground text-xs">
            <QuoteIcon className="size-3" />
            引用 {formatInt(data.citations.length)} 条
          </div>
          <div className="grid gap-2 lg:grid-cols-2">
            {data.citations.map((citation) => (
              <CitationCard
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
    <div className="flex flex-col gap-1.5 border-t pt-2">
      <dl className="flex flex-wrap gap-x-4 gap-y-1 text-muted-foreground text-xs">
        {items.map((item) => (
          <div key={item.label} className="flex items-baseline gap-1">
            <dt>{item.label}</dt>
            <dd className={item.mono ? "font-mono tabular-nums" : "tabular-nums"}>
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
 * 引用卡片。
 *
 * 「查看同页上下文」是旧页面的交互（`page.py:76` 的 hint）：点一下就把
 * 这条片段送回检索区块再查一次 —— 那是"从引用回原文"的唯一路径。
 * 这里用 `section || 前 60 字` 当查询词，与旧页面一致。
 */
function CitationCard({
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
    <div className="flex flex-col gap-2 rounded-lg border p-3">
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge variant="secondary" className="tabular-nums">
          [{citation.index}]
        </Badge>
        <span className="min-w-0 truncate font-medium text-xs" title={citation.filename}>
          {citation.filename}
        </span>
        <span className="shrink-0 text-muted-foreground text-xs tabular-nums">
          p{formatInt(citation.page)}
        </span>
      </div>

      {citation.section ? (
        <div className="truncate text-muted-foreground text-xs" title={citation.section}>
          {citation.section}
        </div>
      ) : null}

      <p className="whitespace-pre-wrap break-words text-xs leading-relaxed">
        {expanded ? citation.quote : citation.quote.slice(0, 160)}
        {!expanded && citation.quote.length > 160 ? "…" : null}
      </p>

      <SimilarityBar distance={citation.distance} />

      <div className="flex flex-wrap items-center gap-1">
        {citation.quote.length > 160 ? (
          <Button
            variant="ghost"
            size="xs"
            onClick={() => setExpanded((value) => !value)}
          >
            {expanded ? "收起" : "展开原文"}
          </Button>
        ) : null}
        <Button
          variant="ghost"
          size="xs"
          onClick={() => onSearchSimilar(query, mode)}
        >
          <SearchIcon />
          同页上下文
        </Button>
      </div>
    </div>
  )
}

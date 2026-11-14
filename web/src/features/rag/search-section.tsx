/**
 * ② 检索页：一个药丸输入行 + 平铺的命中列表。
 *
 * **查询词与数据状态都由页面持有**（`query` / `search` 两个 prop）。
 * 原因是「查看同页上下文」这个交互：点引用上的按钮要把片段送回这里再查一次，
 * 如果 state 在本组件内部，外部就没法触发，也没法让输入框显示"实际查了什么"。
 *
 * ## 为什么不套 Panel
 *
 * 检索页只有一件事：**问一句，看五条**。原来外面那层 Panel 带标题、内边距、
 * 一圈边框，把"输入"和"结果"包成一块卡片 —— 而这两者本来就是这一页的全部
 * 内容，再包一层只是让 832px 的窄列里又少掉 32px。现在输入行直接坐在页面上，
 * 结果列表用自己的 `border-y` 框起来：一张纸，上下两段。
 *
 * 输入从两行 textarea 改成单行药丸（与设计稿一致）。参数栏并到同一行右侧，
 * 因为它调的就是这一行的行为 —— 分开两个行，用户会以为它们和结果有关。
 */

import { SearchIcon, SearchXIcon, XIcon } from "lucide-react"

import { inkButton } from "@/components/assistant-ui/elements/surfaces"
import {
  HitList,
  HitsSummary,
  RerankNote,
  SearchMeta,
} from "@/features/rag/search-hits"
import { RagParamsBar } from "@/features/rag/rag-params"
import { StateEmpty, StateError, StateLoading } from "@/components/state"
import { Textarea } from "@/components/ui/textarea"
import { useAppState } from "@/lib/app-state"
import { useSearch } from "@/features/rag/use-rag"
import type { RagParams } from "@/features/rag/use-rag"
import { cn } from "cn"

/**
 * 输入框剥成"一行文字"。
 *
 * `ui/textarea` 的默认外观（淡底、`rounded-xl`、`min-h-16`、聚焦环）在药丸里
 * 会变成"胶囊里嵌了一块灰"，所以底色、边框、圆角、内边距、聚焦环全部清掉，
 * 只留字号和行高。`field-sizing-content` 保留：内容变长时它撑高而不是出滚动条，
 * 但 `max-h-*` 又把它压回两行以内 —— 超出部分 `overflow-y-auto` 自己滚。
 */
const bareQueryInput =
  "min-h-0 flex-1 resize-none overflow-y-auto border-0 bg-transparent px-0 py-0 text-[13.5px] leading-5 text-foreground shadow-none placeholder:text-muted-foreground/60 hover:bg-transparent focus-visible:bg-transparent focus-visible:ring-0 md:text-[13.5px] dark:bg-transparent dark:hover:bg-transparent dark:focus-visible:bg-transparent"

export function SearchSection({
  params,
  onParamsChange,
  search,
  query,
  onQueryChange,
}: {
  params: RagParams
  onParamsChange: (next: RagParams) => void
  search: ReturnType<typeof useSearch>
  query: string
  onQueryChange: (next: string) => void
}) {
  const { openSettings } = useAppState()
  const { state, run, reset } = search

  const loading = state.phase === "loading"
  const canSubmit = query.trim().length > 0 && !loading
  const hasResult = state.phase === "ready" || state.phase === "error"

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault()
    if (canSubmit) {
      void run(query, params)
    }
  }

  return (
    <div className="flex flex-col gap-5">
      <form onSubmit={handleSubmit} className="flex flex-col gap-2">
        {/* 查询行：药丸输入 + 参数药丸 + 检索。窄屏时输入独占一行
            （`basis-full`），参数和按钮落到下一行 —— 与设计稿一致。 */}
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex h-10 min-h-10 min-w-0 flex-1 basis-full items-center gap-2 rounded-full border border-border/60 bg-background px-4 transition-colors duration-200 focus-within:border-foreground/20 sm:basis-0 dark:bg-popover">
            <SearchIcon className="size-3.5 shrink-0 text-muted-foreground" />
            <Textarea
              value={query}
              onChange={(event) => onQueryChange(event.target.value)}
              placeholder="输入检索词，⌘/Ctrl + Enter 检索"
              rows={1}
              maxLength={500}
              disabled={loading}
              aria-label="检索查询"
              className={cn(bareQueryInput, "max-h-10")}
              onKeyDown={(event) => {
                // Ctrl/Cmd+Enter 提交：单独 Enter 保留换行输入。
                if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                  event.preventDefault()
                  if (canSubmit) {
                    void run(query, params)
                  }
                }
              }}
            />
            {/* 字数放在药丸里而不是另起一行：它是输入框的属性，
                飘到下面会看起来像结果的属性。只在接近上限时才需要看。 */}
            <span className="shrink-0 font-mono text-[10.5px] tabular-nums text-muted-foreground/70">
              {query.trim().length}/500
            </span>
          </div>

          <RagParamsBar
            value={params}
            onChange={onParamsChange}
            disabled={loading}
            size="md"
          />

          <button
            type="submit"
            disabled={!canSubmit}
            className={cn(
              inkButton,
              "h-10 shrink-0 items-center gap-1.5 rounded-full px-4 text-[12px] font-medium disabled:pointer-events-none disabled:opacity-50"
            )}
          >
            {loading ? "检索中" : "检索"}
          </button>

          {hasResult ? (
            <button
              type="button"
              onClick={reset}
              className="inline-flex h-10 shrink-0 items-center gap-1 rounded-full px-3 text-[12px] text-muted-foreground transition-colors duration-200 hover:bg-foreground/[0.06] hover:text-foreground motion-reduce:transition-none"
            >
              <XIcon className="size-3" />
              清空
            </button>
          ) : null}
        </div>
      </form>

      {/* 输入与结果之间不再画线：结果列表自己的 `border-y` 就是那条线，
          再补一条会出现两条挨着的横线，谁也说不清哪条属于谁。 */}
      {loading ? <StateLoading rows={3} rowClassName="h-24" /> : null}

      {state.phase === "error" ? (
        <StateError
          error={state.error}
          onRetry={() => void run(query, params)}
          onOpenToken={() => openSettings("token")}
        />
      ) : null}

      {state.phase === "ready" ? (
        state.data.hits.length === 0 ? (
          <StateEmpty
            icon={<SearchXIcon />}
            title="没有命中"
            description="换个说法试试。"
          />
        ) : (
          <div className="flex flex-col gap-2 duration-200 ease-[cubic-bezier(0.32,0.72,0,1)] motion-safe:animate-in motion-safe:fade-in motion-reduce:animate-none">
            <SearchMeta data={state.data} />
            <div className="flex flex-col gap-1">
              <RerankNote rerank={state.data.rerank} />
              <HitsSummary hits={state.data.hits} />
            </div>
            <div className="mt-1">
              <HitList hits={state.data.hits} />
            </div>
          </div>
        )
      ) : null}

      {state.phase === "idle" ? (
        <StateEmpty
          icon={<SearchIcon />}
          title="输入检索词开始搜索"
          description="支持混合、纯向量、纯关键词三种模式。"
        />
      ) : null}
    </div>
  )
}

/**
 * ② 检索区块。
 *
 * 一个 textarea + 参数栏 + 命中列表。命中卡片见 `search-hits.tsx`。
 *
 * **查询词与数据状态都由页面持有**（`query` / `search` 两个 prop）。
 * 原因是「查看同页上下文」这个交互：点引用卡上的按钮要把片段送回这里再查一次，
 * 如果 state 在本组件内部，外部就没法触发，也没法让 textarea 显示"实际查了什么"。
 */

import { SearchIcon, SearchXIcon, XIcon } from "lucide-react"

import {
  HitsSummary,
  HitList,
  RerankNote,
  SearchMeta,
} from "@/features/rag/search-hits"
import { RagParamsBar } from "@/features/rag/rag-params"
import { Panel, PanelBody } from "@/components/panel"
import { StateEmpty, StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { useAppState } from "@/lib/app-state"
import { useSearch } from "@/features/rag/use-rag"
import type { RagParams } from "@/features/rag/use-rag"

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
  const { setTokenSheetOpen } = useAppState()
  const { state, run, reset } = search

  const loading = state.phase === "loading"
  const canSubmit = query.trim().length > 0 && !loading

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault()
    if (canSubmit) {
      void run(query, params)
    }
  }

  return (
    <Panel
      actions={
        state.phase === "ready" || state.phase === "error" ? (
          <Button variant="ghost" size="sm" onClick={reset}>
            <XIcon />
            清空
          </Button>
        ) : null
      }
    >
      <PanelBody>
        <RagParamsBar
          value={params}
          onChange={onParamsChange}
          disabled={loading}
        />

        <form onSubmit={handleSubmit} className="flex flex-col gap-2">
          <Textarea
            value={query}
            onChange={(event) => onQueryChange(event.target.value)}
            placeholder="输入检索词，⌘/Ctrl + Enter 检索"
            rows={2}
            maxLength={500}
            disabled={loading}
            aria-label="检索查询"
            onKeyDown={(event) => {
              // Ctrl/Cmd+Enter 提交：单独 Enter 在 textarea 里应该换行。
              if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                event.preventDefault()
                if (canSubmit) {
                  void run(query, params)
                }
              }
            }}
          />
          <div className="flex items-center gap-2">
            <Button type="submit" size="sm" disabled={!canSubmit}>
              <SearchIcon />
              {loading ? "检索中" : "检索"}
            </Button>
            <span className="text-muted-foreground text-xs tabular-nums">
              {query.trim().length} / 500
            </span>
          </div>
        </form>

        {loading ? <StateLoading rows={3} rowClassName="h-24" /> : null}

        {state.phase === "error" ? (
          <StateError
            error={state.error}
            onRetry={() => void run(query, params)}
            onOpenToken={() => setTokenSheetOpen(true)}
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
            <div className="flex flex-col gap-2">
              <SearchMeta data={state.data} />
              <RerankNote rerank={state.data.rerank} />
              <HitsSummary hits={state.data.hits} />
              <div className="flex flex-col gap-2 duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] motion-safe:animate-in motion-safe:fade-in">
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
      </PanelBody>
    </Panel>
  )
}

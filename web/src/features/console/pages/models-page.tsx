/**
 * 模型页（只读）：数据只来自 `GET /v1/models`，即聊天页模型选择器的同一个接口，显示用户实际能选到什么。
 * 价格表只读（决策 B1，不加 `/admin/pricing`）：界面只说 `priced` 布尔，$0 不等于免费。
 */

import { useEffect, useState } from "react"
import { BoxesIcon } from "lucide-react"

import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import {
  EmptyState,
  PageHeader,
  Panel,
  StatCard,
  StatCardRow,
  TD_CLASS,
  TH_CLASS,
} from "@/features/console/console-ui"
import { ApiError, fetchModels, type ModelEntry } from "@/lib/api"
import { formatInt, formatUnixTime } from "@/lib/format"
import { cn } from "@/lib/utils"

type ModelsState =
  | { phase: "loading" }
  | { phase: "ready"; models: ModelEntry[]; fetchedAt: number }
  | { phase: "error"; error: ApiError }

/** 空态共用一个常量：每次渲染新建 `[]` 会让下游的依赖比较永远不相等。 */
const EMPTY_MODELS: ModelEntry[] = []

/** 只取一次的 hook：这一页只有一个接口，为 20 行单开文件只增加跳转成本。 */
function useModels() {
  const [state, setState] = useState<ModelsState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    fetchModels(controller.signal)
      .then((response) => {
        if (!cancelled) {
          setState({ phase: "ready", models: response.data, fetchedAt: Date.now() })
        }
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        if (error instanceof ApiError && error.code === "aborted") {
          return
        }
        setState({
          phase: "error",
          error:
            error instanceof ApiError
              ? error
              : new ApiError("network_error", "无法连接到后端服务"),
        })
      })

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [nonce])

  const refresh = () => {
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }

  return { state, refresh }
}

export function ModelsPage() {
  const { state, refresh } = useModels()

  const models = state.phase === "ready" ? state.models : EMPTY_MODELS
  // 直接算不 memo：空态用共享的 `EMPTY_MODELS`，useMemo 在这上面只会每轮重算并让 lint 抱怨依赖不稳定。
  const rows = [...models].sort((left, right) => left.id.localeCompare(right.id))
  const sources = new Set(models.map((model) => model.owned_by)).size
  const unpriced = models.filter((model) => !model.priced).length
  const busy = state.phase === "loading"
  const fetchedAt = state.phase === "ready" ? state.fetchedAt : null

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PageHeader
        title="模型"
        actions={
          <>
            {fetchedAt === null ? null : (
              <span className="text-[11px] text-muted-foreground">
                更新于 {formatUnixTime(Math.floor(fetchedAt / 1000))}
              </span>
            )}
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 px-2.5 text-[11px]"
              onClick={refresh}
              disabled={busy}
            >
              刷新
            </Button>
          </>
        }
      />

      {state.phase === "loading" ? (
        <StateLoading rows={5} />
      ) : state.phase === "error" ? (
        <StateError error={state.error} onRetry={refresh} />
      ) : (
        <>
          <StatCardRow>
            <StatCard label="模型" value={formatInt(models.length)} />
            <StatCard label="来源" value={formatInt(sources)} />
            <StatCard
              label="未收录价格"
              value={formatInt(unpriced)}
              danger={unpriced > 0}
            />
            <StatCard
              label="已收录价格"
              value={formatInt(models.length - unpriced)}
            />
          </StatCardRow>

          <Panel title="模型清单" flush>
            {rows.length === 0 ? (
              <div className="px-4 py-10">
                <EmptyState
                  icon={<BoxesIcon className="size-4" />}
                  title="还没有可用模型"
                />
              </div>
            ) : (
              <div className="min-w-0 overflow-x-auto">
                <table className="w-full min-w-[40rem] border-collapse">
                  <thead className="bg-foreground/[0.03]">
                    <tr>
                      <th className={TH_CLASS}>模型</th>
                      <th className={TH_CLASS}>来源</th>
                      <th className={cn(TH_CLASS, "text-right")}>价格</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {rows.map((model) => (
                      <tr key={model.id} className="hover:bg-foreground/[0.02]">
                        <td className={cn(TD_CLASS, "font-mono text-[12px]")}>{model.id}</td>
                        <td className={cn(TD_CLASS, "font-mono text-[12px] text-muted-foreground")}>
                          {model.owned_by}
                        </td>
                        <td className={cn(TD_CLASS, "text-right")}>
                          {model.priced ? (
                            <span className="text-[11px] text-muted-foreground">已收录</span>
                          ) : (
                            <span className="text-[11px] text-amber-600 dark:text-amber-400">
                              未收录
                            </span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>

        </>
      )}
    </div>
  )
}

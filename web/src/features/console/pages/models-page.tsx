/**
 * 模型页（只读）。
 *
 * 数据只有一个来源：`GET /v1/models` —— 它就是聊天页模型选择器用的那个接口
 * （内置 provider + 全部自定义 provider 的并集），所以这一页显示的正是
 * 「用户实际能选到什么」，而不是另算一份。
 *
 * 版式照 new-api 的「模型」页：KPI 卡 + 一张表格卡片。P1 那版按来源分组画成一
 * 串「标题 + 圆角块」，模型一多就要滚很久；表格一屏能扫完，排序也稳定。
 *
 * ## 为什么这里没有价格
 *
 * 决策 B1：价格表只读，本期**不新增** `/admin/pricing`。价格真源是仓库里的
 * `src/lab/data/pricing.json`，改它等于改代码、要过 review 与发布流程。
 * 界面能说的只有 `priced` 这个布尔：价格表认不认识这个模型。
 * 不认识时成本会落 0，页脚必须说清「$0 不等于免费」。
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

/**
 * 只取一次的 hook。
 *
 * 没有单独的 hook 文件：这一页只有一个接口、一份数据，没有别处会复用它
 * （仪表盘用的是另一个接口的 by_model）。为 20 行开一个文件只增加跳转成本。
 */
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
  // 直接算，不 memo：`models` 是每次渲染都新建的数组字面量（空态那条），
  // useMemo 在这上面只会每轮都重算一遍，反而让 lint 抱怨依赖不稳定。
  const rows = [...models].sort((left, right) => left.id.localeCompare(right.id))
  const sources = new Set(models.map((model) => model.owned_by)).size
  const unpriced = models.filter((model) => !model.priced).length
  const busy = state.phase === "loading"
  const fetchedAt = state.phase === "ready" ? state.fetchedAt : null

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PageHeader
        title="模型"
        description="聊天页能选到的全部模型，来自 GET /v1/models（内置 + 自定义渠道的并集）。"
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
            <StatCard label="模型" value={formatInt(models.length)} hint="可被选择的数量" />
            <StatCard label="来源" value={formatInt(sources)} hint="按 owned_by 去重" />
            <StatCard
              label="未收录价格"
              value={formatInt(unpriced)}
              hint="成本会按 0 计，不等于免费"
              danger={unpriced > 0}
            />
            <StatCard
              label="价格表"
              value="只读"
              hint="改价格走代码评审与发布（决策 B1）"
            />
          </StatCardRow>

          <Panel title="模型清单" description="按模型 id 排序；价格收录状态来自 pricing.json" flush>
            {rows.length === 0 ? (
              <div className="px-4 py-10">
                <EmptyState
                  icon={<BoxesIcon className="size-4" />}
                  title="还没有可用模型"
                  description="先去「渠道」页配一家上游，并把模型目录填上，这里就会出现。"
                />
              </div>
            ) : (
              <div className="min-w-0 overflow-x-auto">
                <table className="w-full min-w-[40rem] border-collapse">
                  <thead className="bg-foreground/[0.03]">
                    <tr>
                      <th className={TH_CLASS}>模型 ID</th>
                      <th className={TH_CLASS}>来源（owned_by）</th>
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

          <Panel title="关于价格">
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              价格真源是仓库里的 <span className="font-mono">src/lab/data/pricing.json</span>
              ，界面只读：改价格要过代码评审与发布流程（决策 B1）。表里没有的模型，
              成本按 0 记但**不代表免费** —— 日志页会把它标成「未收录」而不是
              <span className="font-mono"> $0.000000</span>，以免读成「白嫖成功」。
            </p>
          </Panel>
        </>
      )}
    </div>
  )
}

/**
 * 模型页（P1，只读）。
 *
 * 数据只有一个来源：`GET /v1/models` —— 它就是聊天页模型选择器用的那个接口
 * （内置 provider + 全部自定义 provider 的并集），所以这一页显示的正是
 * 「用户实际能选到什么」，而不是另算一份。
 *
 * ## 为什么这里没有价格
 *
 * 决策 B1：价格表只读，本期**不新增** `/admin/pricing`。价格真源是仓库里的
 * `src/lab/data/pricing.json`，改它等于改代码、要过 review 与发布流程。
 * 界面能说的只有 `priced` 这个布尔：价格表认不认识这个模型。
 * 不认识时成本会落 0，页脚必须说清「$0 不等于免费」，否则读者会把
 * 「没收录」读成「不要钱」。
 */

import { useEffect, useState } from "react"
import { RefreshCwIcon } from "lucide-react"

import { StateError, StateLoading } from "@/components/state"
import { Button } from "@/components/ui/button"
import { ConsolePage } from "@/features/console/console-page"
import { ApiError, fetchModels, type ModelEntry } from "@/lib/api"
import { formatInt, formatUnixTime } from "@/lib/format"
import { cn } from "cn"

type ModelsState =
  | { phase: "loading" }
  | { phase: "ready"; models: ModelEntry[]; fetchedAt: number }
  | { phase: "error"; error: ApiError }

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
          setState({
            phase: "ready",
            models: response.data,
            fetchedAt: Date.now(),
          })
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

/** 按 `owned_by` 分组，组内按 id 排序；组顺序按首个模型的 id 排，保证稳定。 */
function groupByOwner(models: ModelEntry[]): [string, ModelEntry[]][] {
  const groups = new Map<string, ModelEntry[]>()
  for (const model of models) {
    const owner = model.owned_by === "" ? "（未知来源）" : model.owned_by
    const bucket = groups.get(owner)
    if (bucket === undefined) {
      groups.set(owner, [model])
    } else {
      bucket.push(model)
    }
  }
  return [...groups.entries()]
    .map(([owner, entries]) => [
      owner,
      [...entries].sort((left, right) => left.id.localeCompare(right.id)),
    ] as [string, ModelEntry[]])
    .sort((left, right) => left[0].localeCompare(right[0]))
}

export function ModelsPage() {
  const { state, refresh } = useModels()
  const busy = state.phase === "loading"
  const fetchedAt = state.phase === "ready" ? state.fetchedAt : null

  const models = state.phase === "ready" ? state.models : []
  const unpriced = models.filter((model) => !model.priced).length
  const groups = groupByOwner(models)

  return (
    <ConsolePage title="模型" hint="只读 · 价格表随代码发布">
      <div className="flex flex-col gap-6">
        <div className="flex items-start justify-between gap-4">
          <p className="min-w-0 text-xs leading-relaxed text-muted-foreground">
            与实际可选的模型同一份数据（`/v1/models`）。这里的每一行都能在聊天页的
            模型选择器里选到；反过来，选不到的不会出现在这里。
          </p>
          <div className="flex shrink-0 flex-col items-end gap-1">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={refresh}
              disabled={busy}
              className="h-7 px-2.5 text-[11px]"
            >
              <RefreshCwIcon className="size-3.5" aria-hidden="true" />
              刷新
            </Button>
            <p className="font-mono text-[11px] tabular-nums text-muted-foreground/60">
              {fetchedAt === null
                ? "尚未更新"
                : `更新于 ${formatUnixTime(Math.floor(fetchedAt / 1000))}`}
            </p>
          </div>
        </div>

        {state.phase === "loading" ? (
          <StateLoading rows={4} />
        ) : state.phase === "error" ? (
          <StateError error={state.error} onRetry={refresh} />
        ) : models.length === 0 ? (
          <p className="text-xs leading-relaxed text-muted-foreground">
            一个模型都没有。内置 provider 要在 <span className="font-mono">.env</span>{" "}
            里配 <span className="font-mono">LLM_BASE_URL</span> 与{" "}
            <span className="font-mono">LLM_MODEL</span>，自定义 provider 在「渠道」页。
          </p>
        ) : (
          <>
            <p className="text-[11px] tabular-nums text-muted-foreground">
              {formatInt(models.length)} 个模型 · {formatInt(groups.length)} 个来源
              {unpriced > 0 ? ` · ${formatInt(unpriced)} 个未收录价格` : null}
            </p>

            <div className="flex min-w-0 flex-col gap-6">
              {groups.map(([owner, entries]) => (
                <section key={owner} className="min-w-0">
                  <div className="mb-2 flex items-baseline justify-between gap-3">
                    <h2 className="font-mono text-[11px] tracking-tight text-muted-foreground">
                      {owner}
                    </h2>
                    <p className="text-[11px] tabular-nums text-muted-foreground/60">
                      {formatInt(entries.length)} 个
                    </p>
                  </div>
                  <ul className="flex min-w-0 flex-col">
                    {entries.map((model) => (
                      <li
                        key={model.id}
                        className="flex min-w-0 items-center justify-between gap-3 rounded-lg px-2 py-1.5 transition-colors duration-200 hover:bg-foreground/[0.03] motion-reduce:transition-none"
                      >
                        <span
                          title={model.id}
                          className="min-w-0 truncate font-mono text-[13px]"
                        >
                          {model.id}
                        </span>
                        <span
                          className={cn(
                            "shrink-0 text-[11px]",
                            model.priced
                              ? "text-muted-foreground"
                              : "text-muted-foreground/60"
                          )}
                          title={
                            model.priced
                              ? "价格表里收录了这个模型，成本可计算"
                              : "价格表里没有这个模型，成本会落 0 —— 不等于免费"
                          }
                        >
                          {model.priced ? "已收录价格" : "未收录价格"}
                        </span>
                      </li>
                    ))}
                  </ul>
                </section>
              ))}
            </div>

            <p className="text-[11px] leading-relaxed text-muted-foreground">
              价格表随代码发布（决策 B1）：界面只读，不提供编辑。改价格要动
              <span className="font-mono"> src/lab/data/pricing.json </span>
              并走一次发布 —— 这样成本数字有 review 记录，不会被人手改成「看起来对」。
            </p>
          </>
        )}
      </div>
    </ConsolePage>
  )
}

/**
 * 模型目录：内置（`.env` 指定的那个）+ 全部自定义 provider 的模型。
 *
 * 为什么单独一个 hook 而不是塞进 `use-chat`：
 * `use-chat` 管的是「一次对话的生命周期」（发送 / 流式累积 / 中止 / 报错），
 * 而模型清单是**配置**，它比任何一次对话活得更久，也不该因为一次对话失败而重建。
 * 混在一起会让 `use-chat` 的依赖数组里多出一个和消息流无关的 fetch。
 *
 * 三态怎么处理：模型清单**失败不影响发消息**（不选模型就走默认部署），
 * 所以这里不弹错误框 —— 把失败降级成「选择器里多一条不可选说明」，
 * 让对话本身照常可用。这是本仓唯一允许「静默降级」的地方，理由在调用侧注释。
 *
 * 为什么接受 `storageKey`：对话页与问答页的模型是两个独立决定
 * （「聊天想用便宜的」「问答想用准的」），共用一个 key 会让在对话页换模型时
 * 悄悄改掉问答页的选择，而用户在问答页看不到那个控件被动过。
 */

import { useCallback, useEffect, useState } from "react"

import { useAppState } from "@/lib/app-state"
import {
  ApiError,
  fetchModels,
  readStoredModel,
  writeStoredModel,
  type ModelEntry,
} from "@/lib/api"

/**
 * Radix 的 Select 不允许 `value=""`（空串会被当成「未选中」而退化成 placeholder），
 * 所以「不指定模型」需要一个哨兵值。用具名常量而不是字面量 `"-"`，
 * 否则哪天要改就得全局搜。
 */
export const DEFAULT_MODEL_VALUE = "__default__"

export type ModelCatalogState =
  | { phase: "loading" }
  | { phase: "ready"; models: ModelEntry[] }
  | { phase: "error"; error: ApiError }

export function useModelCatalog(storageKey: string) {
  // 设置抽屉关掉时重新拉一次：用户刚在里面加了 provider / 改了模型，
  // 回到页面就该看见。依赖 `settingsOpen` 而不是「设置里的保存事件」，
  // 因为保存可能是删除、可能是取消后重来，唯一可靠的信号是抽屉关闭。
  const { settingsOpen } = useAppState()
  // 初值即 loading：effect 里不用再 setState 一次（同 AppStateProvider 的理由）。
  const [state, setState] = useState<ModelCatalogState>({ phase: "loading" })
  const [selected, setSelectedState] = useState<string>(() =>
    readStoredModel(storageKey)
  )

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    fetchModels(controller.signal)
      .then((payload) => {
        if (cancelled) {
          return
        }
        setState({ phase: "ready", models: payload.data })
        // 自愈：存着的模型已经被删掉（provider 删了，或上游下架了模型）。
        // 不清掉的话，每次发消息都带着一个不存在的 provider 前缀 ——
        // 后端会回 422（`unknown_model`），用户看到报错却不知道要改哪里。
        // 清空 = 回到默认部署，行为与「从没选过」一致。
        setSelectedState((current) => {
          if (!current) {
            return current
          }
          if (payload.data.some((item) => item.id === current)) {
            return current
          }
          writeStoredModel(storageKey, "")
          return ""
        })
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
  }, [settingsOpen, storageKey])

  /** 选中并持久化。传空串 / 哨兵值都表示「回到默认部署」。 */
  const setSelected = useCallback(
    (next: string) => {
      const normalized = next === DEFAULT_MODEL_VALUE ? "" : next
      writeStoredModel(storageKey, normalized)
      setSelectedState(normalized)
    },
    [storageKey]
  )

  return { state, selected, setSelected }
}

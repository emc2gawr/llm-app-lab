/**
 * 模型目录：内置默认 + 自定义 provider 的模型；清单失败只降级选择器，不阻断发消息。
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

/** Radix Select 不接受 `value=""`（会退化成 placeholder），「不指定模型」用它做哨兵。 */
export const DEFAULT_MODEL_VALUE = "__default__"

export type ModelCatalogState =
  | { phase: "loading" }
  | { phase: "ready"; models: ModelEntry[] }
  | { phase: "error"; error: ApiError }

export function useModelCatalog(storageKey: string) {
  // 设置抽屉关闭时重拉：保存可能是删除或取消，抽屉关闭是唯一可靠的刷新信号。
  const { settingsOpen } = useAppState()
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
        // 自愈：存着的模型已被删掉就清空，否则每次发消息都带不存在的 provider → 422。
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

/**
 * 知识库文档列表的数据钩子：拉列表 + 删文档。
 *
 * 三态骨架与 `use-index-info.ts` / `use-rag.ts` 一致：初始 `loading`、
 * AbortController、`aborted` 静默丢弃、`network_error` 上报健康度。
 *
 * 为什么删除之后重新拉一次列表，而不是本地把那一行摘掉：
 * 列表里那一行是**后端聚合出来的**（切片数是 count 子查询、大小是 stat），
 * 本地摘掉快是快，但一旦删除失败或部分成功，界面和库里就对不上了，而且没有任何
 * 地方会纠正它 —— 直到用户手动刷新。多一次请求换"界面永远等于库里"，值。
 */

import { useCallback, useEffect, useRef, useState } from "react"

import {
  ApiError,
  deleteDocument,
  listDocuments,
  type DocumentListItem,
} from "@/lib/api"
import { useAppState } from "@/lib/app-state"

export type DocumentsState =
  | { phase: "loading" }
  | { phase: "ready"; documents: DocumentListItem[]; total: number }
  | { phase: "error"; error: ApiError }

function asApiError(error: unknown, fallback: string): ApiError {
  if (error instanceof ApiError) {
    return error
  }
  return new ApiError("internal_error", fallback)
}

export function useDocuments() {
  const { reportHealth } = useAppState()
  const [state, setState] = useState<DocumentsState>({ phase: "loading" })
  // 正在删的那份。列宽里那个 spinner 靠它，`null` 表示没有删除在飞。
  const [deletingId, setDeletingId] = useState<string | null>(null)
  const [deleteError, setDeleteError] = useState<ApiError | null>(null)
  const [nonce, setNonce] = useState(0)
  const listController = useRef<AbortController | null>(null)
  const deleteController = useRef<AbortController | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    listController.current = controller
    let cancelled = false

    listDocuments(controller.signal)
      .then((data) => {
        if (cancelled) {
          return
        }
        setState({ phase: "ready", documents: data.documents, total: data.total })
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        const apiError = asApiError(error, "无法读取知识库列表")
        if (apiError.code === "aborted") {
          return
        }
        if (apiError.code === "network_error") {
          reportHealth({ ok: false, error: apiError })
        }
        setState({ phase: "error", error: apiError })
      })

    return () => {
      cancelled = true
      controller.abort()
    }
  }, [nonce, reportHealth])

  // 卸载时掐掉正在飞的删除请求。不掐的话，请求回来时组件已经没了，
  // 白白多一次 setState（React 18 不会警告，但状态确实写到了已卸载的组件上）。
  useEffect(() => {
    return () => {
      deleteController.current?.abort()
    }
  }, [])

  const refresh = useCallback(() => {
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

  const remove = useCallback(
    async (documentId: string) => {
      deleteController.current?.abort()
      const controller = new AbortController()
      deleteController.current = controller
      setDeletingId(documentId)
      setDeleteError(null)

      try {
        await deleteDocument(documentId, controller.signal)
        reportHealth({ ok: true })
        // 删完重新拉：见文件头那段理由。
        setState({ phase: "loading" })
        setNonce((current) => current + 1)
      } catch (error) {
        const apiError = asApiError(error, "删除失败")
        if (apiError.code === "aborted") {
          return
        }
        if (apiError.code === "network_error") {
          reportHealth({ ok: false, error: apiError })
        }
        setDeleteError(apiError)
      } finally {
        setDeletingId(null)
      }
    },
    [reportHealth]
  )

  /** 关掉删除失败的提示。刷新列表不算"清除错误"，两件事分开。 */
  const dismissDeleteError = useCallback(() => {
    setDeleteError(null)
  }, [])

  return { state, deletingId, deleteError, refresh, remove, dismissDeleteError }
}

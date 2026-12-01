/**
 * 知识库文档列表的数据钩子：拉列表 + 删文档；删除后重新拉列表，行是后端聚合的。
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

/** 关掉删除失败的提示；刷新列表不算清除错误。 */
  const dismissDeleteError = useCallback(() => {
    setDeleteError(null)
  }, [])

  return { state, deletingId, deleteError, refresh, remove, dismissDeleteError }
}

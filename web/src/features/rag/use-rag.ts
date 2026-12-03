/** RAG 三个区块的数据钩子（上传 / 检索 / 问答，彼此独立，一个失败不影响另外两个）；初始态 idle，请求带 AbortController，`aborted` 静默丢弃，`network_error` 上报健康度。 */

import { useCallback, useEffect, useRef, useState } from "react"

import {
  ApiError,
  ask as askRequest,
  search as searchRequest,
  uploadDocument,
} from "@/lib/api"
import type {
  AskResponse,
  DocumentOut,
  SearchMode,
  SearchResponse,
} from "@/lib/api"
import { useAppState } from "@/lib/app-state"

/** 检索与问答共用的三个参数。 */
export type RagParams = {
  topK: number
  mode: SearchMode
  /** 精排开关。关掉再跑一次同一问题是这页最重要的对照实验。 */
  rerank: boolean
}

/** 后端 `top_k` 的合法区间（`SearchHit`/`AskRequest` 都是 1..20）。 */
export const TOP_K_MIN = 1
export const TOP_K_MAX = 20

/** 把用户手输的 Top-K 收进合法区间；空输入按 1 处理。 */
export function clampTopK(value: number): number {
  if (!Number.isFinite(value)) {
    return TOP_K_MIN
  }
  return Math.min(TOP_K_MAX, Math.max(TOP_K_MIN, Math.round(value)))
}

function asApiError(error: unknown, fallback: string): ApiError {
  if (error instanceof ApiError) {
    return error
  }
  return new ApiError("internal_error", fallback)
}


export type UploadState =
  | { phase: "idle" }
  | { phase: "uploading"; filename: string }
  | { phase: "done"; result: DocumentOut }
  | { phase: "error"; error: ApiError }

/** 文档上传；`history` 只是本页会话记录（后端没有列文档接口），用来看到 `created` 由 true 变 false。 */
export function useUpload() {
  const { reportHealth } = useAppState()
  const [state, setState] = useState<UploadState>({ phase: "idle" })
  const [history, setHistory] = useState<DocumentOut[]>([])
  const controllerRef = useRef<AbortController | null>(null)

  useEffect(() => {
    return () => {
      controllerRef.current?.abort()
    }
  }, [])

  const upload = useCallback(
    async (file: File) => {
      controllerRef.current?.abort()
      const controller = new AbortController()
      controllerRef.current = controller
      setState({ phase: "uploading", filename: file.name })

      try {
        const result = await uploadDocument(file, controller.signal)
        setState({ phase: "done", result })
        setHistory((previous) => [result, ...previous].slice(0, 5))
        reportHealth({ ok: true })
      } catch (error) {
        const apiError = asApiError(error, "上传失败")
        if (apiError.code === "aborted") {
          setState({ phase: "idle" })
          return
        }
        if (apiError.code === "network_error") {
          reportHealth({ ok: false, error: apiError })
        }
        setState({ phase: "error", error: apiError })
      }
    },
    [reportHealth]
  )

  const reset = useCallback(() => {
    setState({ phase: "idle" })
  }, [])

  return { state, history, upload, reset }
}


export type SearchState =
  | { phase: "idle" }
  | { phase: "loading" }
  | { phase: "ready"; data: SearchResponse }
  | { phase: "error"; error: ApiError }

export function useSearch() {
  const { reportHealth } = useAppState()
  const [state, setState] = useState<SearchState>({ phase: "idle" })
  const controllerRef = useRef<AbortController | null>(null)

  useEffect(() => {
    return () => {
      controllerRef.current?.abort()
    }
  }, [])

  const run = useCallback(
    async (query: string, params: RagParams) => {
      const trimmed = query.trim()
      if (!trimmed) {
        return
      }
      controllerRef.current?.abort()
      const controller = new AbortController()
      controllerRef.current = controller
      setState({ phase: "loading" })

      try {
        const data = await searchRequest(
          {
            q: trimmed,
            top_k: params.topK,
            mode: params.mode,
            rerank: params.rerank,
          },
          controller.signal
        )
        setState({ phase: "ready", data })
        reportHealth({ ok: true })
      } catch (error) {
        const apiError = asApiError(error, "检索失败")
        if (apiError.code === "aborted") {
          return
        }
        if (apiError.code === "network_error") {
          reportHealth({ ok: false, error: apiError })
        }
        setState({ phase: "error", error: apiError })
      }
    },
    [reportHealth]
  )

  const reset = useCallback(() => {
    setState({ phase: "idle" })
  }, [])

  return { state, run, reset }
}


export type AskState =
  | { phase: "idle" }
  | { phase: "loading" }
  | { phase: "ready"; data: AskResponse }
  | { phase: "error"; error: ApiError }

/** 一轮问答：问题与答案一起留着，切页再回来还能看到对话。 */
export type AskTurn =
  | { id: string; question: string; phase: "loading" }
  | { id: string; question: string; phase: "ready"; data: AskResponse }
  | { id: string; question: string; phase: "error"; error: ApiError }

/** 带引用的问答：`model` 只影响生成（检索 embedding 入库时就定了）；`sessionId` 每轮带上，成功后退回 `body.session_id || 旧值`，「新会话」清空。 */
export function useAsk() {
  const { reportHealth } = useAppState()
  const [turns, setTurns] = useState<AskTurn[]>([])
  const [sessionId, setSessionId] = useState<string | null>(null)
  const controllerRef = useRef<AbortController | null>(null)
  const counterRef = useRef(0)

  useEffect(() => {
    return () => {
      controllerRef.current?.abort()
    }
  }, [])

  const patch = useCallback((id: string, next: AskTurn) => {
    setTurns((previous) => previous.map((turn) => (turn.id === id ? next : turn)))
  }, [])

  const run = useCallback(
    async (question: string, params: RagParams, model = "") => {
      const trimmed = question.trim()
      if (!trimmed) {
        return
      }
      controllerRef.current?.abort()
      const controller = new AbortController()
      controllerRef.current = controller
      const id = `turn-${++counterRef.current}`
      setTurns((previous) => [...previous, { id, question: trimmed, phase: "loading" }])

      try {
        const data = await askRequest(
          {
            question: trimmed,
            top_k: params.topK,
            mode: params.mode,
            rerank: params.rerank,
            session_id: sessionId,
            // 空串 → 不传，后端用默认部署；生成模型与 params 里的检索参数不是一类东西。
            model: model || null,
          },
          controller.signal
        )
        // 后端在第一轮生成 session_id 并在响应里回传，这里接住了才能续多轮。
        setSessionId((previous) => data.session_id || previous)
        patch(id, { id, question: trimmed, phase: "ready", data })
        reportHealth({ ok: true })
      } catch (error) {
        const apiError = asApiError(error, "提问失败")
        if (apiError.code === "aborted") {
          // 被取消的那轮不留在对话里：它既没有答案，也不是用户要的结果。
          setTurns((previous) => previous.filter((turn) => turn.id !== id))
          return
        }
        if (apiError.code === "network_error") {
          reportHealth({ ok: false, error: apiError })
        }
        patch(id, { id, question: trimmed, phase: "error", error: apiError })
      }
    },
    [patch, reportHealth, sessionId]
  )

  const resetSession = useCallback(() => {
    setSessionId(null)
    setTurns([])
  }, [])

  const busy = turns.some((turn) => turn.phase === "loading")

  return { turns, sessionId, busy, run, resetSession }
}

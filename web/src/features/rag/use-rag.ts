/**
 * RAG 三个区块的数据钩子：上传 / 检索 / 问答。
 *
 * 三个钩子刻意彼此独立 —— **一个区块失败不影响另外两个**。
 * 检索挂了不该把刚上传成功的文档结果清掉，问答挂了也不该让命中列表消失；
 * 老页面的 `#rag-*-status` 就是各管各的，这里保持同样的隔离。
 *
 * 共同的三个细节：
 * 1. 初始态一律是 `idle`，不在 effect 里 setState 进 loading（会触发
 *    `react/set-state-in-effect`，而且多一次无谓渲染）；
 * 2. 每次请求带 AbortController，卸载时 abort，`aborted` 错误静默丢弃；
 * 3. 断连（`network_error`）时通过 `reportHealth` 纠正左下角的后端状态 ——
 *    否则页面说「连不上」、侧栏还说「已连接」，跟模块 3 修过的是同一个毛病。
 */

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

// ---------------------------------------------------------------------------
// ① 上传
// ---------------------------------------------------------------------------

export type UploadState =
  | { phase: "idle" }
  | { phase: "uploading"; filename: string }
  | { phase: "done"; result: DocumentOut }
  | { phase: "error"; error: ApiError }

/**
 * 文档上传。
 *
 * `history` 只是本页会话内的记录：后端没有「列文档」的接口
 * （`/v1/documents` 只有 POST），所以这里不假装能列出语料库。
 * 它存在的意义是让同一文件连传两次时能当场看到 `created` 从 true 变 false。
 */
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

// ---------------------------------------------------------------------------
// ② 检索
// ---------------------------------------------------------------------------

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

// ---------------------------------------------------------------------------
// ③ 问答
// ---------------------------------------------------------------------------

export type AskState =
  | { phase: "idle" }
  | { phase: "loading" }
  | { phase: "ready"; data: AskResponse }
  | { phase: "error"; error: ApiError }

/**
 * 带引用的问答。
 *
 * `model` 参数只影响**生成**：检索用的 embedding 模型在入库时就定了，
 * 不在这个请求里（见 `GET /v1/index-info`）。前端把它单独传进来而不是塞进
 * `RagParams`，是因为检索页也要用 `RagParams`，而检索页没有生成段。
 *
 * `sessionId` 的三个约定（照抄 `page.py:974-981` 的客户端契约）：
 * - 每轮请求都带上它，为空时后端按单轮处理；
 * - 成功回来后 `sessionId = body.session_id || 旧值` —— 后端会在第一轮生成；
 * - 「新会话」把它清空，多轮与单轮的切换就靠这一个按钮。
 */
export function useAsk() {
  const { reportHealth } = useAppState()
  const [state, setState] = useState<AskState>({ phase: "idle" })
  const [sessionId, setSessionId] = useState<string | null>(null)
  const controllerRef = useRef<AbortController | null>(null)

  useEffect(() => {
    return () => {
      controllerRef.current?.abort()
    }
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
      setState({ phase: "loading" })

      try {
        const data = await askRequest(
          {
            question: trimmed,
            top_k: params.topK,
            mode: params.mode,
            rerank: params.rerank,
            session_id: sessionId,
            // 空串 → 不传，后端用默认部署。第三参是「生成段用谁」，
            // 与 params 里的检索参数不是一类东西：检索参数两页共享，
            // 生成模型是问答页自己的选择。
            model: model || null,
          },
          controller.signal
        )
        // 后端在第一轮生成 session_id 并在响应里回传，这里接住了才能续多轮。
        setSessionId((previous) => data.session_id || previous)
        setState({ phase: "ready", data })
        reportHealth({ ok: true })
      } catch (error) {
        const apiError = asApiError(error, "提问失败")
        if (apiError.code === "aborted") {
          return
        }
        if (apiError.code === "network_error") {
          reportHealth({ ok: false, error: apiError })
        }
        setState({ phase: "error", error: apiError })
      }
    },
    [reportHealth, sessionId]
  )

  const resetSession = useCallback(() => {
    setSessionId(null)
    setState({ phase: "idle" })
  }, [])

  return { state, sessionId, run, resetSession }
}

/**
 * ① 对话页的数据层：流式与非流式两条路径，共用一条消息列表。
 *
 * 为什么两种模式都要留着（交接文档 §8.1）：这是唯一能当场对照
 * 「同样的请求，流式和非流式差在哪」的地方 —— 流式逐字到达，
 * 非流式要等服务端算完再一次性给。两条路径都带 token 与成本：
 * 流式的用量来自收尾帧（后端通过 `stream_options.include_usage` 拿到后回传）。
 *
 * 两条路径写同一条消息列表，靠 `meta.mode` 区分来源，
 * 界面上能直接看出哪条是流式产物、哪条带了用量。
 *
 * **多轮上下文**：`/v1/chat/completions` 是 OpenAI 兼容的无状态接口 ——
 * 服务端不记对话，历史必须由客户端每轮全量带上。所以这里用 `turnsRef`
 * 作为权威消息源，发请求时把最近若干轮压成 `messages`。过滤规则见
 * `buildHistory()`，那三条各自对着一个真实的坏情况。
 */

import { useCallback, useEffect, useRef, useState } from "react"

import { useAppState } from "@/lib/app-state"
import {
  ApiError,
  chatCompletion,
  streamChat,
  type ChatMessage,
  type Usage,
} from "@/lib/api"

/** 上下文窗口：最近 20 轮。一问一答算一轮，所以是 40 条消息。 */
export const MAX_HISTORY_ROUNDS = 20
const MAX_HISTORY_MESSAGES = MAX_HISTORY_ROUNDS * 2

/** 一条助手消息的调用元信息。两条路径都可能有 usage，流式拿不到时为空。 */
export type TurnMeta = {
  mode: "stream" | "once"
  requestId: string | null
  latencyMs: number
  model?: string
  provider?: string
  usage?: Usage
  /** 输出字数：流式路径下唯一实时可得的体积指标，非流式也有。 */
  chars?: number
  /** 这条回复没说完（用户中途停止，或请求失败时只到一半）。见 `ChatTurn.incomplete`。 */
  incomplete?: boolean
  /**
   * 这一轮开始的那一刻（`Date.now()` 的毫秒数）。
   *
   * 界面用它显示「几秒前」这种相对时间 —— 参考产品的助手消息头部就是这个
   * 样子。选毫秒数而不是 ISO 字符串：`meta` 是原样存进 JSONB 的，数字更小，
   * 也免掉「字符串解析失败」这一类坏情况。
   */
  at?: number
}

export type ChatTurn = {
  id: string
  role: "user" | "assistant"
  content: string
  meta?: TurnMeta
}

export type ChatState =
  | { phase: "idle" }
  | { phase: "sending"; mode: "stream" | "once" }
  | { phase: "streaming"; requestId: string | null }
  | { phase: "error"; error: ApiError }

let counter = 0
function nextId(): string {
  counter += 1
  return `turn-${counter}`
}

/**
 * 把界面上的消息列表压成请求里的 `messages`。
 *
 * 三条规则，每条都对着一个真实的坏情况：
 *
 * 1. **空正文不发**。后端 `ChatMessage.content` 是 `min_length=1`，发空串直接
 *    422。流式首字未到达时的助手占位正好是空串。
 * 2. **没说完的半句话不发**（`meta.incomplete`）。留着它，模型会以为那就是
 *    它的完整回答，然后顺着半句话往下续写。
 * 3. **只留最近 `MAX_HISTORY_MESSAGES` 条**。每轮重发全历史，`prompt_tokens`
 *    会随对话线性增长；20 轮封顶足够接住「它」「上面那个」这类指代，又不至于
 *    把一次普通对话顶到模型的上下文上限。
 */
function buildHistory(turns: ChatTurn[]): ChatMessage[] {
  return turns
    .filter((turn) => !turn.meta?.incomplete && turn.content.trim().length > 0)
    .slice(-MAX_HISTORY_MESSAGES)
    .map((turn) => ({ role: turn.role, content: turn.content }))
}

export function useChat() {
  const { reportHealth } = useAppState()
  const [state, setState] = useState<ChatState>({ phase: "idle" })
  const [turns, setTurns] = useState<ChatTurn[]>([])
  const controllerRef = useRef<AbortController | null>(null)
  /**
   * `turns` 的镜像，但**同步**更新。
   *
   * `sendStream` 必须在 append 之后立刻读到最新列表去拼历史，而 `useState`
   * 的更新是异步的；有了这个 ref，`sendStream` 的依赖数组里也不必塞 `turns`
   * —— 否则流式每一帧 `patch` 都会让两个 callback 重建一遍。
   *
   * 唯一写入口是 `commit()`，所以两个值不会分叉。
   */
  const turnsRef = useRef<ChatTurn[]>([])

  const commit = useCallback((next: ChatTurn[]) => {
    turnsRef.current = next
    setTurns(next)
  }, [])

  useEffect(() => {
    return () => {
      controllerRef.current?.abort()
    }
  }, [])

  /** 直接读 `turnsRef`，不走函数式更新：ref 是同步的，连发两次也不丢。 */
  const append = useCallback(
    (turn: ChatTurn) => {
      commit([...turnsRef.current, turn])
    },
    [commit]
  )

  /** 流式过程中不断改写最后一条助手消息的正文。 */
  const patch = useCallback(
    (id: string, next: Partial<ChatTurn>) => {
      commit(turnsRef.current.map((turn) => (turn.id === id ? { ...turn, ...next } : turn)))
    },
    [commit]
  )

  /** 移除一条消息。中止时如果连首字都没收到，这个空轮次不该留在列表里。 */
  const drop = useCallback(
    (id: string) => {
      commit(turnsRef.current.filter((turn) => turn.id !== id))
    },
    [commit]
  )

  const sendStream = useCallback(
    async (text: string, requestedModel?: string) => {
      const prompt = text.trim()
      if (!prompt) {
        return
      }

      // 先定格「这一轮之前」的对话，再往列表里追加本轮的两条。
      const history = buildHistory(turnsRef.current)

      controllerRef.current?.abort()
      const controller = new AbortController()
      controllerRef.current = controller

      append({ id: nextId(), role: "user", content: prompt })
      const assistantId = nextId()
      append({ id: assistantId, role: "assistant", content: "" })
      setState({ phase: "sending", mode: "stream" })

      const started = performance.now()
      const firedAt = Date.now()
      let accumulated = ""
      let requestId: string | null = null
      let model: string | undefined
      let usage: Usage | undefined

      try {
        await streamChat({
          messages: [...history, { role: "user", content: prompt }],
          // 空字符串 = 不指定，走默认部署。后端把 undefined / 空串都当"没传"。
          model: requestedModel || null,
          signal: controller.signal,
          onStart: (id) => {
            requestId = id
            // 响应头一到就切到 streaming，状态条从「请求中」变「流式接收中」。
            setState({ phase: "streaming", requestId: id })
          },
          onDelta: (delta) => {
            accumulated += delta
            patch(assistantId, { content: accumulated })
          },
          onModel: (next) => {
            model = next
          },
          onUsage: (next) => {
            usage = next
          },
        })

        patch(assistantId, {
          meta: {
            mode: "stream",
            requestId,
            latencyMs: Math.round(performance.now() - started),
            chars: accumulated.length,
            model,
            usage,
            at: firedAt,
          },
        })
        setState({ phase: "idle" })
        reportHealth({ ok: true })
      } catch (error) {
        const apiError = asApiError(error, "流式对话失败")
        if (apiError.code === "aborted") {
          if (accumulated.length === 0) {
            // 一个 token 都没收到就中止了：把这条空气泡删掉，
            // 否则界面上会永远挂着一个「等待首字…」的转圈。
            drop(assistantId)
          } else {
            // 已经收到部分文本：保留下来并标记来源，不当作失败。
            // 但它没说完，标成 incomplete 就别让它进下一轮的上下文。
            patch(assistantId, {
              meta: {
                mode: "stream",
                requestId,
                latencyMs: Math.round(performance.now() - started),
                chars: accumulated.length,
                model,
                usage,
                incomplete: true,
                at: firedAt,
              },
            })
          }
          setState({ phase: "idle" })
          return
        }
        // 失败路径和「主动停止」一样要收拾掉空气泡：否则页面上会同时出现
        // 错误框和一个永远转圈的「等待首字…」—— 那正是 §12.3 第 5 条禁止的
        // 「无限转圈」。已经收到部分文本的话保留下来，用户看得见断在哪。
        if (accumulated.length === 0) {
          drop(assistantId)
        } else {
          patch(assistantId, {
            meta: {
              mode: "stream",
              requestId,
              latencyMs: Math.round(performance.now() - started),
              chars: accumulated.length,
              model,
              usage,
              incomplete: true,
              at: firedAt,
            },
          })
        }
        if (apiError.code === "network_error") {
          reportHealth({ ok: false, error: apiError })
        }
        setState({ phase: "error", error: apiError })
      }
    },
    [append, drop, patch, reportHealth]
  )

  const sendOnce = useCallback(
    async (text: string, requestedModel?: string) => {
      const prompt = text.trim()
      if (!prompt) {
        return
      }

      const history = buildHistory(turnsRef.current)

      controllerRef.current?.abort()
      const controller = new AbortController()
      controllerRef.current = controller

      append({ id: nextId(), role: "user", content: prompt })
      setState({ phase: "sending", mode: "once" })

      const started = performance.now()
      const firedAt = Date.now()
      try {
        const body = await chatCompletion(
          {
            messages: [...history, { role: "user", content: prompt }],
            model: requestedModel || null,
            stream: false,
          } as ChatRequestPayload,
          controller.signal
        )
        append({
          id: nextId(),
          role: "assistant",
          content: body.choices[0]?.message.content ?? "",
          meta: {
            mode: "once",
            requestId: body.id ?? null,
            latencyMs: Math.round(performance.now() - started),
            model: body.model,
            provider: body.provider,
            usage: body.usage,
            at: firedAt,
          },
        })
        setState({ phase: "idle" })
        reportHealth({ ok: true })
      } catch (error) {
        const apiError = asApiError(error, "对话失败")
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
    [append, reportHealth]
  )

  /** 中途停止：只对流式有意义，非流式请求本身很快就回来了。 */
  const stop = useCallback(() => {
    controllerRef.current?.abort()
  }, [])

  const clear = useCallback(() => {
    controllerRef.current?.abort()
    commit([])
    setState({ phase: "idle" })
  }, [commit])

  /**
   * 整体替换消息列表。两个调用点：切到另一通历史对话、新建一通空对话。
   *
   * 不走 `append`/`patch` 是因为那两者都是「在现有列表上叠加」的语义，
   * 而这里的语义是「换一份」。也顺手 abort：如果正在流式收字，那是上一通
   * 对话的回复，落到新对话里就成了串台。
   */
  const replaceTurns = useCallback(
    (next: ChatTurn[]) => {
      controllerRef.current?.abort()
      commit(next)
      setState({ phase: "idle" })
    },
    [commit]
  )

  /**
   * 只保留前 `count` 条消息，后面的丢掉。
   *
   * 唯一用途是**重试**：重试要把那条用户消息重新发一次，如果只是再 append
   * 一遍，列表里就出现两条一模一样的提问；而且上一条失败的助手回复会留在
   * 中间，下一轮拼历史时模型会看见一个空回复。截断到那条消息之前，
   * 「重试」才真的等价于「把这次问答撤回重做一遍」。
   *
   * `turnsRef` 是同步更新的，所以紧跟其后的 `sendStream` 读到的是截断后的列表。
   */
  const rewindTo = useCallback(
    (count: number) => {
      controllerRef.current?.abort()
      const next = turnsRef.current.slice(0, Math.max(0, count))
      commit(next)
      setState({ phase: "idle" })
    },
    [commit]
  )

  return {
    state,
    turns,
    busy: state.phase === "sending" || state.phase === "streaming",
    streaming: state.phase === "streaming",
    sendStream,
    sendOnce,
    stop,
    clear,
    rewindTo,
    replaceTurns,
  }
}

/** `chatCompletion` 的入参类型没导出，这里用结构化写法描述一遍，避免 any。 */
type ChatRequestPayload = {
  messages: ChatMessage[]
  /** 空 = 走默认部署。 */
  model?: string | null
  stream?: boolean
}

/** 把任意异常收敛成 `ApiError`，顺带给出能直接显示的中文兜底文案。 */
function asApiError(error: unknown, fallback: string): ApiError {
  if (error instanceof ApiError) {
    return error
  }
  const message = error instanceof Error ? error.message : fallback
  return new ApiError("internal_error", message)
}

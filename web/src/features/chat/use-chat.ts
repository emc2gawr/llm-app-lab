/**
 * ① 对话页的数据层：流式（stream）/ 非流式（once）/ Agent 三条路径共用一条消息列表，靠 `meta.mode` 区分来源。
 * `/v1/chat/completions` 是无状态接口，历史必须由客户端每轮全量带上：`turnsRef` 是权威消息源，过滤规则见 `buildHistory()`。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react"

import { useAppState } from "@/lib/app-state"
import { readThinking } from "@/features/chat/use-thinking"
import { readWebSearch } from "@/features/chat/use-web-search"
import {
  ApiError,
  cancelAgentRun,
  chatCompletion,
  listPendingApprovals,
  respondToApproval,
  streamAgent,
  streamChat,
  type AgentApprovalOutcome,
  type AgentApprovalRequest,
  type AgentStopReason,
  type AgentTodoItem,
  type ChatMessage,
  type ContextCompaction,
  type Usage,
  type WebSearchReport,
} from "@/lib/api"

/**
 * 一次工具调用 + 它的结果，摊平成一条：后端 `StepTrace` 是**按轮分组**的，但 SSE 帧是**扁平**的
 * （`tool_call` / `tool_result` 各一帧、各带 `tool_call_id`），前端按 id 合成一条；轮次（`step`）只用来排序分组，不参与配对。
 */
export type ToolStep = {
  step: number
  toolCallId: string
  toolName: string
  /** 模型给的原始 JSON 字符串，不解析 —— 折叠区展示的就是模型的原话。 */
  arguments: string
  /** 结果还没回来时是 false。流式过程中会短暂出现。 */
  settled: boolean
  ok: boolean
  /** 护栏拦下的重复调用。不是失败：工具压根没执行。 */
  blocked: boolean
  content: string
  error: string | null
  durationMs: number
  /**
   * 这次调用的审批结局。`null` 表示不需要审批（读工具）或还在等。必须和 `ok` 分开：
   * `ok === false` 有六七种原因，其中只有审批那几种是用户自己做过的决定，混在一起说成"失败"用户会去找参数错误。
   */
  approval: AgentApprovalOutcome | null
  /**
   * 这一步之前的思考链（推理模型才有）。**不是一步**：界面显示在这一行上方，不参与步数统计。空串表示上游没给。
   */
  reasoning: string
  /**
   * 这次调用带回来的待办清单。**只有 `todo_write` 会给**，其余是空数组；存在轨迹里而不是只存 meta，
   * 因为展开这一行时要能看见"它当时写下的是这份清单"—— 那是这次调用的参数，不是整轮的结果。
   */
  todos: AgentTodoItem[]
}

/** 一条助手消息的调用元信息。两条路径都可能有 usage，流式拿不到时为空。 */
export type TurnMeta = {
  /**
   * `stream` = `/v1/chat/completions`；`once` = 非流式；`agent` = 带工具的 `/v1/agent/chat`。三者分开而不是复用
   * `stream`：界面要能一眼看出「这条回答是 Agent 自己调工具查出来的」还是「纯模型背出来的」，两者可信度不一样。
   */
  mode: "stream" | "once" | "agent"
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
   * 这一轮的思考过程（推理模型才有）。流式期间由本文件追加，落库时由 `chat-session.ts` 的 `buildMeta` 塞进 `meta`
   * —— `chat_messages.meta` 是 JSONB、后端不解释，加字段不需要迁移；刷新后 `fromDetail` 会读回 `turn.reasoning`。
   * 有工具的那些步各自在 `steps[].reasoning` 里，这里存的是整轮的累计（和流式期间看到的一致）。
   */
  reasoning?: string
  /**
   * 这一轮的可见片段（思考段与联网块，按发生顺序）。**写进 meta 落库**：没有它，切走再回来就只剩正文，
   * 思考和搜索记录会凭空消失。
   */
  parts?: ChatPart[]
  /**
   * Agent 这一轮的工具轨迹。**只在 `mode === "agent"` 且真的调过工具时才有**。不单独存一张表：轨迹是这条消息的
   * 一部分（换一条消息就没有意义），而 `meta` 是后端只保管不解释的 JSONB —— 代价是后端查询看不见工具名。
   */
  steps?: ToolStep[]
  /**
   * 护栏为什么停下。`final` 之外的两个都意味着**答案是被截断的**：`max_steps` 步数用尽、`token_budget` 预算用尽。
   * 三者要分开存，否则界面上「跑满步数的答案」和「正常结束的答案」长得一模一样。
   */
  stopReason?: AgentStopReason
  /**
   * 这一轮里上下文被压缩了几次。存**次数**而不是被压掉的条数：条数是差异化细节，而「这条回答是在上下文被截过
   * 之后才写出来的」才是用户需要知道的事 —— 它解释了「它为什么忘了前面那句话」。
   */
  compactions?: number
  /**
   * 这一轮开始的那一刻（`Date.now()` 的毫秒数）。界面用它显示「几秒前」；选毫秒而不是 ISO 字符串：`meta` 是原样
   * 存进 JSONB 的，数字更小，也免掉「字符串解析失败」这一类坏情况。
   */
  at?: number
  /**
   * 这一轮最后的待办清单（`todo_write` 的结果）。跟着助手消息走而不是单独存一份全局状态：清单是"这一轮打算做什么"，
   * 换一通对话就该消失；放这里还顺带解决刷新复原 —— 只要 `chat-session.ts` 的白名单认它。
   */
  todos?: AgentTodoItem[]
}

/**
 * 一轮请求进行中的可变草稿：`sendStream` 与 `sendAgent` 的**开头和收尾完全一样**，只有中间「怎么读流」不同，
 * 收进一个对象才能共用同一份收尾与失败处理 —— 否则「空回复要删掉气泡」这类规则只会在其中一条路径上被改对。
 */
type TurnDraft = {
  started: number
  firedAt: number
  accumulated: string
  /** 这一轮的思考过程（推理模型才有），正文到达后丢弃。 */
  reasoning?: string
  /** 这一轮的可视片段：思考段与联网块按发生顺序排，正文永远在最后。 */
  parts?: ChatPart[]
  requestId: string | null
  model?: string
  usage?: Usage
  steps: ToolStep[]
  stopReason?: AgentStopReason
  /** 本轮累计压缩次数。压缩是流中途发生的事，只能一路累加。 */
  compactions: number
  /** 本轮最后一次 `todo_write` 的清单。没调过就是 undefined。 */
  todos?: AgentTodoItem[]
}

/**
 * 一张等待答复的审批卡。除帧里给的字段，还带上 `arguments`：审批帧刻意不带参数副本（见 `api.ts` 的说明），
 * 但界面必须让用户看见"它到底要做什么"，所以注册时按 `toolCallId` 去轨迹里捞一次原文，捞不到就退回帧里的 `preview`。
 */
export type PendingApproval = AgentApprovalRequest & {
  /** 参数原文。空串表示没找到那次 `tool_call`。 */
  argumentsText: string
}

/** 聊天轮里的一个可视片段：一段思考，或一次联网。按到达顺序渲染，正文在最后。 */
export type ChatPart =
  | { kind: "thinking"; text: string }
  | { kind: "search"; report: WebSearchReport }

/** 追加思考增量：紧挨着的上一个片段是思考就续写，否则新起一段。 */
export function appendThought(parts: ChatPart[] | undefined, delta: string): ChatPart[] {
  const current = parts ?? []
  const last = current[current.length - 1]
  if (last?.kind === "thinking") {
    return [...current.slice(0, -1), { kind: "thinking", text: last.text + delta }]
  }
  return [...current, { kind: "thinking", text: delta }]
}

export type ChatTurn = {
  id: string
  role: "user" | "assistant"
  content: string  /**
   * 这一轮模型说出的思考过程。**只在流式过程中有意义**：正文一到就不再显示，也不写进会话历史 ——
   * 它不是消息的一部分，只是"正在等正文"时的临时内容。
   */
  reasoning?: string
  /**
   * 这一轮的可视片段：思考 → 联网 → 再思考。落库时由 `chat-session.ts` 写进 `meta`，
   * 切换会话或刷新后靠它还原；联网关掉时不会出现，仍走 `reasoning`。
   */
  parts?: ChatPart[]
  /** 搜索发出去了、结果还没回来的那几秒：折叠块据此显示「正在搜索」。 */
  webSearchPending?: boolean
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
 * 把界面上的消息列表压成请求里的 `messages`。三条规则各自对着一个真实的坏情况：
 * 1. **空正文不发**（后端 `content` 是 `min_length=1`，发空串直接 422；流式首字未到时的助手占位正好是空串）；
 * 2. **没说完的半句话不发**（`meta.incomplete`）：留着它模型会以为那就是完整回答，顺着半句话往下续写；
 * 3. **不再按条数截断**（旧的 `.slice(-40)` 会静默丢消息，用户只觉得模型变笨、忘了前面说的）—— 超窗交给后端压成摘要重发。
 * `skip` 是「前多少条已被摘要代表」，是 **`turns` 里的下标**，必须**在 filter 之前** slice，否则过滤会把下标整体挪位。
 */
function buildHistory(turns: ChatTurn[], skip = 0): ChatMessage[] {
  return turns.slice(skip).filter(isSendable).map(toChatMessage)
}

/**
 * 这条消息能不能进请求。抽成函数是为了让「发出去的条数」和「`turns` 里的下标」之间只有**唯一**一份过滤条件
 * （`buildHistory` 与 `advanceCovered` 共用）；各写一遍，加第三条规则时必漏一边 —— 症状是压缩后多发或少发，不报错。
 */
function isSendable(turn: ChatTurn): boolean {
  return !turn.meta?.incomplete && turn.content.trim().length > 0
}

function toChatMessage(turn: ChatTurn): ChatMessage {
  return { role: turn.role, content: turn.content }
}

/**
 * 「后端说它压掉了前 `dropped` 条」→「这在 `turns` 里是第几条」。不能直接用 `skip + dropped`：`dropped` 数的是
 * **发出去的那些消息**，而 `turns` 里还夹着空正文和没说完的半句话 —— 差一条，下一次请求就会把已经压进摘要的原文
 * 再发一遍（既费 token 又和摘要重复）。走同一套 `isSendable` 逐条数过去，下标才对得上；找不到那么多条
 * （`dropped` 比实际发出去的多，例如后端多算了一条摘要消息）就停在末尾，宁可多发原文，也不要下标越界把整段历史抹掉。
 */
function advanceCovered(turns: ChatTurn[], skip: number, dropped: number): number {
  if (dropped <= 0) {
    return skip
  }
  let index = Math.max(0, skip)
  let seen = 0
  while (index < turns.length && seen < dropped) {
    if (isSendable(turns[index])) {
      seen += 1
    }
    index += 1
  }
  return index
}

/** 空清单的稳定引用：`useMemo` 返回新 `[]` 会让下游每个 memo 都失效。 */
const EMPTY_TODOS: AgentTodoItem[] = []

export function useChat() {
  const { reportHealth } = useAppState()
  const [state, setState] = useState<ChatState>({ phase: "idle" })
  const [turns, setTurns] = useState<ChatTurn[]>([])
  /**
   * 正在等用户答复的审批。放在 hook 里而不是审批卡组件里：对话页在切 Tab 时是**隐藏而不是卸载**，
   * 但一旦哪天改成卸载，组件内的队列会跟着消失 —— 卡片没了，后端还在 120 秒里等一个永远不会来的答复。
   */
  const [pendingApprovals, setPendingApprovals] = useState<PendingApproval[]>([])
  /** 正在提交答复的审批 id。点过之后按钮要立刻失效，否则会连点两次。 */
  const [answeringId, setAnsweringId] = useState<string | null>(null)
  const controllerRef = useRef<AbortController | null>(null)
  /** 当前这一轮 Agent run 的 id（来自响应头 `X-Run-Id`）；纯文本流没有，保持 null。 */
  const activeRunIdRef = useRef<string | null>(null)
  /**
   * `turns` 的镜像，但**同步**更新：`sendStream` 必须在 append 之后立刻读到最新列表去拼历史，而 `useState` 是异步的；
   * 有了它依赖数组里也不必塞 `turns`（否则流式每一帧 `patch` 都会让两个 callback 重建一遍）。唯一写入口是 `commit()`。
   */
  const turnsRef = useRef<ChatTurn[]>([])
  /**
   * 已经被压缩掉的早期历史的摘要。它和 `turns` 是**两份不同的东西**：`turns` 是界面要显示的全部消息（一条不少，
   * 用户往上滚还能看到），而发送请求时只需要「摘要 + 还没被压缩的部分」—— 把被压缩的原文再发一遍等于压缩白做。
   * 这两个值只影响**发送窗口**，不影响渲染：收到压缩事件时已有的 `turns` 一条都不能删，删了用户就没法往回看。
   */
  const [summary, setSummary] = useState<string | null>(null)
  /**
   * `turns` 里前多少条已经被 `summary` 代表。用**计数**而不是记录 id 集合：后端压缩的是消息序列前缀的一个连续
   * 区间，存一个数字就够了，而且不会随着 `turns` 增长而膨胀。
   */
  const [coveredMessages, setCoveredMessages] = useState(0)

  const commit = useCallback((next: ChatTurn[]) => {
    turnsRef.current = next
    setTurns(next)
  }, [])

  /**
   * 收到一次压缩结果：记下摘要，把「发送窗口」往前移。只改发送窗口，**不动 `turns`** —— 界面上那些被压缩的
   * 消息必须一条不少地留着，否则用户往上滚就看不到自己说过什么；「压缩」只发生在那份发给模型的副本上。
   * 必须用函数式更新累加：一轮里可能压缩不止一次，两次拿到的都是同一份旧快照，`prev + dropped` 才不会被覆盖。
   */
  const applyCompaction = useCallback(
    (compaction: ContextCompaction): boolean => {
      // 摘要为空就**不动窗口**：这是一条防静默丢数据的保险 —— `dropped` 一加，那几条原文本轮就不再发了，如果摘要
      // 又没拿到，这段历史等于凭空消失（模型看不到、用户也不知道）。宁可多发几十条原文，也不要发一段没有替身的空白。
      // 真实触发场景：老版本 / 精简配置的帧里只有 `summary_chars`，没有 `summary`。
      if (compaction.summary.length === 0) {
        return false
      }
      // 换算见 `advanceCovered`：`dropped` 是「发出去的第几条」，不是「turns 的第几条」；函数式更新保证一轮里压缩多次时读到最新窗口。
      setCoveredMessages((prev) =>
        advanceCovered(turnsRef.current, prev, compaction.dropped)
      )
      setSummary(compaction.summary)
      return true
    },
    []
  )

  useEffect(() => {
    return () => {
      controllerRef.current?.abort()
    }
  }, [])

  /**
   * 刷新页面后把后端还挂着的审批找回来：SSE 帧随连接一起没了，但单子还在等。
   * 只拉一次，之后的新单子都由帧推过来；`argumentsText` 只能是空串（参数原文在刷新前的轨迹里），卡片照样能答复。
   */
  useEffect(() => {
    let cancelled = false
    listPendingApprovals()
      .then((items) => {
        if (cancelled || items.length === 0) return
        setPendingApprovals((current) => {
          const seen = new Set(current.map((item) => item.approvalId))
          const restored = items
            .filter((item) => !seen.has(item.approvalId))
            .map((item) => ({ ...item, argumentsText: "" }))
          return [...current, ...restored]
        })
      })
      .catch(() => {
        // 拉不到就算了：答不上话的审批会以 tool_result 帧回来，不需要额外打扰用户。
      })
    return () => {
      cancelled = true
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

  /**
   * 收尾与失败收拾，两条发送路径共用。规则只有一条但有四个出口：**没收到任何正文就别留空气泡** ——
   * 留着它界面上会永远挂着一个「正在输入…」的转圈（交接文档 §12.3 第 5 条禁止的「无限转圈」）；
   * 收到了一部分就留着并标 `incomplete`，用户看得见断在哪。
   */
  const settle = useCallback(
    (
      assistantId: string,
      draft: TurnDraft,
      error: unknown,
      fallback: string,
      mode: TurnMeta["mode"] = "stream"
    ): ApiError => {
      const apiError = asApiError(error, fallback)
      if (draft.accumulated.length === 0) {
        drop(assistantId)
      } else {
        patch(assistantId, {
          meta: {
            // 保留调用方给的 mode：Agent 失败时若降级成 `stream`，「这条是 Agent 答的」这个事实就丢了，而它正是用户要看的。
            mode,
            requestId: draft.requestId,
            latencyMs: Math.round(performance.now() - draft.started),
            chars: draft.accumulated.length,
            model: draft.model,
            usage: draft.usage,
            incomplete: true,
            at: draft.firedAt,
            // 轨迹也一起留着 —— 失败时「它调了什么、卡在哪」才是关键信息。
            steps: draft.steps.length > 0 ? [...draft.steps] : undefined,
            stopReason: draft.stopReason,
            compactions: draft.compactions > 0 ? draft.compactions : undefined,
          },
        })
      }
      if (apiError.code === "aborted") {
        // 用户主动停止不是故障：不弹错误框，也不污染后端健康状态。
        setState({ phase: "idle" })
        return apiError
      }
      if (apiError.code === "network_error") {
        reportHealth({ ok: false, error: apiError })
      }
      setState({ phase: "error", error: apiError })
      return apiError
    },
    [drop, patch, reportHealth]
  )

  const sendStream = useCallback(
    async (text: string, requestedModel?: string) => {
      const prompt = text.trim()
      if (!prompt) {
        return
      }

      // 先定格「这一轮之前」的对话，再往列表里追加本轮的两条；已被压成摘要的前缀不再重发（那份历史由 `context_summary` 代表）。
      const history = buildHistory(turnsRef.current, coveredMessages)

      controllerRef.current?.abort()
      const controller = new AbortController()
      controllerRef.current = controller

      append({ id: nextId(), role: "user", content: prompt })
      const assistantId = nextId()
      // 搜索打开时先把「搜索中」占位挂上：结果回来之前折叠块要有东西可显示。
      const searchOn = readWebSearch()
      append({
        id: assistantId,
        role: "assistant",
        content: "",
        ...(searchOn ? { webSearchPending: true } : {}),
      })
      setState({ phase: "sending", mode: "stream" })

      const draft: TurnDraft = {
        started: performance.now(),
        firedAt: Date.now(),
        accumulated: "",
        requestId: null,
        steps: [],
        compactions: 0,
      }

      try {
        await streamChat({
          messages: [...history, { role: "user", content: prompt }],
          // 空字符串 = 不指定，走默认部署。后端把 undefined / 空串都当"没传"。
          model: requestedModel || null,
          // 显式传 `null` 而不是省略：后端两种都接，但 `null` 能表达「我知道这个字段存在、现在没有」，少一个 key 就多一处「是没传还是传丢了」。
          context_summary: summary,
          // 开关关掉时明确让上游别思考（打开 / 未设置 = 不表态，走厂商默认）。
          thinking: readThinking() ? undefined : false,
          // 关掉时省略而不是传 false：字段不出现在请求里，抓包一眼能看出「这次没开搜索」。
          web_search: readWebSearch() ? true : undefined,
          signal: controller.signal,
          onStart: (id) => {
            draft.requestId = id
            // 响应头一到就切到 streaming，状态条从「请求中」变「流式接收中」。
            setState({ phase: "streaming", requestId: id })
          },
          onDelta: (delta) => {
            draft.accumulated += delta
            patch(assistantId, { content: draft.accumulated })
          },
          onReasoning: (text) => {
            if (draft.parts !== undefined) {
              // 联网轮里的思考按块排：搜索之后到达的推理单独成段，作为「再思考总结」那一块。
              draft.parts = appendThought(draft.parts, text)
              patch(assistantId, { parts: draft.parts })
              return
            }
            // 思考内容**保留**在这条消息上：折叠块随时可以展开回看。但只留最后两万字 —— 思考偶尔会很长，
            // 长对话里逐条累积起来是几十 MB 级内存，而回看时没人会翻到最早那几句。
            draft.reasoning = ((draft.reasoning ?? "") + text).slice(-20000)
            patch(assistantId, { reasoning: draft.reasoning })
          },
          onModel: (next) => {
            draft.model = next
          },
          onUsage: (next) => {
            draft.usage = next
          },
          onCompacted: (compacted) => {
            // 只有真的换上摘要才记一次：`applyCompaction` 会拒收空摘要，那种情况下窗口没动，角标也不该说「压缩过」。
            if (applyCompaction(compacted)) {
              draft.compactions += 1
            }
          },
          onWebSearch: (report) => {
            // 每轮联网一个折叠块，思考块与它按到达顺序交错。
            draft.parts = [...(draft.parts ?? []), { kind: "search", report }]
            patch(assistantId, {
              parts: draft.parts,
              webSearchPending: false,
            })
          },
          onWebThink: (delta) => {
            // 决策模型的思考：它先想「要不要搜、搜什么」，这段排在第一块。
            draft.parts = appendThought(draft.parts, delta)
            patch(assistantId, {
              parts: draft.parts,
              webSearchPending: false,
            })
          },
        })

        patch(assistantId, {
          // 搜索帧可能根本没来（开关开着但后端拒了 / 帧丢了）：收流时一并撤掉占位。
          webSearchPending: false,
          meta: {
            mode: "stream",
            requestId: draft.requestId,
            latencyMs: Math.round(performance.now() - draft.started),
            chars: draft.accumulated.length,
            model: draft.model,
            usage: draft.usage,
            at: draft.firedAt,
            compactions: draft.compactions > 0 ? draft.compactions : undefined,
          },
        })
        setState({ phase: "idle" })
        reportHealth({ ok: true })
      } catch (error) {
        settle(assistantId, draft, error, "流式对话失败")
      }
    },
    [append, applyCompaction, coveredMessages, patch, reportHealth, settle, summary]
  )

  /**
   * 带工具的流式对话（`/v1/agent/chat`）：除正文外还会收到 `tool_call` / `tool_result` / `agent_finished` 三种帧，
   * **轨迹在流里就一路 patch 进 meta**（一个跑 3 步的 Agent 要十几秒，中途界面不变用户会以为卡死）。
   * 轨迹与正文分开累积：`tool_result` 的 `content` 是**喂给模型的原始文本**（可能含整段文档片段），
   * 混在一起会让界面把「查到的资料」当成「模型的回答」显示出来。
   */
  const sendAgent = useCallback(
    async (text: string, requestedModel?: string) => {
      const prompt = text.trim()
      if (!prompt) {
        return
      }

      const history = buildHistory(turnsRef.current, coveredMessages)

      controllerRef.current?.abort()
      const controller = new AbortController()
      controllerRef.current = controller

      append({ id: nextId(), role: "user", content: prompt })
      const assistantId = nextId()
      append({ id: assistantId, role: "assistant", content: "" })
      setState({ phase: "sending", mode: "stream" })
      // 思考帧先到、工具调用后到：暂存这一段，等 `tool_call` 到来时挂到那一步上。放局部变量而不是 draft 字段：
      // 它不是要渲染的独立条目，只是同一个事件的两个半截，写进 draft 会让 `flushSteps` 多存一份没有归属的文本。
      let pendingReasoning = ""


      const draft: TurnDraft = {
        started: performance.now(),
        firedAt: Date.now(),
        accumulated: "",
        requestId: null,
        steps: [],
        compactions: 0,
      }

      /**
       * 把当前轨迹拍一份快照写进 meta。必须复制数组（`[...draft.steps]`）：`patch` 只是把 meta 对象塞进 React state，
       * 直接存同一个数组引用，后续 `push` 会让「上一帧的 meta」也跟着变，React 的浅比较就发现不了变化 —— 折叠区不刷新。
       */
      const flushSteps = () => {
        patch(assistantId, {
          meta: {
            mode: "agent",
            requestId: draft.requestId,
            latencyMs: Math.round(performance.now() - draft.started),
            chars: draft.accumulated.length,
            model: draft.model,
            usage: draft.usage,
            at: draft.firedAt,
            steps: [...draft.steps],
            todos: draft.todos,
            stopReason: draft.stopReason,
            compactions: draft.compactions > 0 ? draft.compactions : undefined,
          },
        })
      }

      try {
        await streamAgent({
          messages: [...history, { role: "user", content: prompt }],
          model: requestedModel || null,
          // 这条路径（`fireStream` 的 `agent` 分支）后端只有一套预算，所以请求体里没有任何预算字段 —— 要调就得改后端的常量。
          context_summary: summary,
          signal: controller.signal,
          onStart: (id) => {
            draft.requestId = id
            setState({ phase: "streaming", requestId: id })
          },
          onDelta: (delta) => {
            draft.accumulated += delta
            patch(assistantId, { content: draft.accumulated })
          },
          onModel: (next) => {
            draft.model = next
          },
          onUsage: (next) => {
            draft.usage = next
          },
          onRunId: (runId) => {
            activeRunIdRef.current = runId
          },
          onThinking: (thought) => {
            // 思考先到、工具调用后到（同一步里顺序固定），暂存下来等 `tool_call` 把它挂到那一步上。
            pendingReasoning = thought.text
          },
          onToolCall: (call) => {
            draft.steps.push({
              step: call.step,
              toolCallId: call.toolCallId,
              toolName: call.toolName,
              arguments: call.arguments,
              reasoning: pendingReasoning,
              settled: false,
              ok: true,
              blocked: false,
              content: "",
              error: null,
              durationMs: 0,
              approval: null,
              todos: [],
            })
            pendingReasoning = ""
            flushSteps()
          },
          onToolResult: (result) => {
            // 按 `tool_call_id` 回填，而不是按顺序配对：并行工具调用回来的顺序不保证与发出顺序一致
            // （后端 `for call in tool_calls` 是顺序执行，但降级到并行实现时就不是了）；按 id 配对不用改这里。
            const index = draft.steps.findIndex(
              (item) => item.toolCallId === result.toolCallId
            )
            const entry = {
              step: result.step,
              toolCallId: result.toolCallId,
              toolName: result.toolName,
              arguments: index >= 0 ? draft.steps[index].arguments : "",
              reasoning: index >= 0 ? draft.steps[index].reasoning : "",
              settled: true,
              ok: result.ok,
              blocked: result.blocked,
              content: result.content,
              error: result.error,
              durationMs: result.durationMs,
              approval: result.approval,
              todos: result.todos,
            }
            if (result.todos.length > 0) {
              // 整份替换的语义（后端也是这么定义的）：新清单来了就顶掉旧的，不是合并 ——
              // 合并出来的清单既不是模型以为的那份，也不是用户刚才看到的那份。
              draft.todos = result.todos
            }
            if (index >= 0) {
              draft.steps[index] = entry
            } else {
              // 没见过这个 id 的 `tool_call` 帧（理论上不会发生）。留着记录，比悄悄丢掉好 ——
              // 丢掉之后界面会显示「调用了 1 个工具」但实际有 2 条结果，数字对不上且无从查起。
              draft.steps.push(entry)
            }
            flushSteps()
          },
          onApprovalRequest: (request) => {
            // 参数从轨迹里按 id 找回来：审批帧不带参数副本（会让两份拷贝漂移），但用户要判断"这件事该不该做"，必须看得见路径和内容。
            const source = draft.steps.find(
              (item) => item.toolCallId === request.toolCallId
            )
            setPendingApprovals((current) => [
              ...current.filter((item) => item.approvalId !== request.approvalId),
              { ...request, argumentsText: source?.arguments ?? "" },
            ])
          },
          onCompacted: (compacted) => {
            if (applyCompaction(compacted)) {
              draft.compactions += 1
            }
          },
          onFinished: (finished) => {
            draft.stopReason = finished.stopReason
          },
        })

        activeRunIdRef.current = null
        flushSteps()
        setState({ phase: "idle" })
        reportHealth({ ok: true })
      } catch (error) {
        // 失败时也带上轨迹与 mode：用户最想知道的恰恰是「它调了哪些工具、卡在哪一步」，丢掉等于把唯一有用的排查信息扔掉。
        settle(assistantId, draft, error, "Agent 对话失败", "agent")
      }
    },
    [append, applyCompaction, coveredMessages, patch, reportHealth, settle, summary]
  )

  const sendOnce = useCallback(
    async (text: string, requestedModel?: string) => {
      const prompt = text.trim()
      if (!prompt) {
        return
      }

      const history = buildHistory(turnsRef.current, coveredMessages)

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
            context_summary: summary,
            thinking: readThinking() ? undefined : false,
          } as ChatRequestPayload,
          controller.signal
        )
        // 非流式没有 `context_compacted` 帧，压缩结果挂在响应体上。收下它，否则下一次请求又会把这一整段原文重新发一遍 —— 压缩白做，而且每轮都会再撞一次窗口。
        const compactedOnce = body.compaction
          ? applyCompaction(body.compaction)
          : false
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
            // 非流式一次请求至多压缩一次，所以是 0/1；和流式一样按「真的换上摘要了」算，而不是按响应里带没带这个字段算。
            compactions: compactedOnce ? 1 : undefined,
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
    [append, applyCompaction, coveredMessages, reportHealth, summary]
  )

  /**
   * 答复一张审批卡。失败不弹错：网络断掉时后端那边会超时变成 `unavailable`（拒绝），该做的事本来就不会发生；
   * 这里只把卡片从队列里拿掉 —— 留着它让用户反复点一个永远发不出去的请求，比拿掉更糟。
   */
  const answerApproval = useCallback(
    async (approvalId: string, decision: "allowed-once" | "rejected") => {
      setAnsweringId(approvalId)
      try {
        await respondToApproval(approvalId, decision)
      } catch {
        // 见上：静默。真正需要用户知道的结局会由 `tool_result` 帧带来。
      } finally {
        setAnsweringId(null)
        setPendingApprovals((current) =>
          current.filter((item) => item.approvalId !== approvalId)
        )
      }
    },
    []
  )

  /**
   * 收掉这一轮：先取 runId 再 abort —— abort 只断 SSE，后端那条 run 还在跑（工具可能正在执行），
   * 不显式取消就白烧 token。非 Agent 流没有 runId，这一步自然跳过。
   */
  const abortActiveRun = useCallback(() => {
    const runId = activeRunIdRef.current
    activeRunIdRef.current = null
    controllerRef.current?.abort()
    if (runId !== null) {
      // 尽力而为：run 可能刚好自己结束，取消回 404 / `cancelled: false` 都不该影响界面收尾。
      void cancelAgentRun(runId).catch(() => {})
    }
  }, [])

  /**
   * 中途停止：只对流式有意义，非流式请求本身很快就回来了。顺手清空待审批 —— 停掉之后后端会撤回登记的单子，
   * 那些 id 再答复过去只会拿到 `applied: false`，留着卡片等于让用户点一个必定无效的按钮。
   */
  const stop = useCallback(() => {
    abortActiveRun()
    setPendingApprovals([])
  }, [abortActiveRun])

  const clear = useCallback(() => {
    abortActiveRun()
    setPendingApprovals([])
    commit([])
    // 摘要属于「这通对话的上下文」，清空消息就必须一起清：留着它，下一轮会带着一段已经不存在的历史的摘要发出去，模型会答非所问。
    setSummary(null)
    setCoveredMessages(0)
    setState({ phase: "idle" })
  }, [abortActiveRun, commit])

  /**
   * 整体替换消息列表。两个调用点：切到另一通历史对话、新建一通空对话。不走 `append`/`patch` 是因为那两者都是
   * 「在现有列表上叠加」的语义，而这里的语义是「换一份」。也顺手 abort：正在流式收的是上一通对话的回复，落到新对话里就成了串台。
   */
  const replaceTurns = useCallback(
    (next: ChatTurn[]) => {
      abortActiveRun()
      // 换了一通对话，上一通留下的审批单在新对话里既没意义也不好回答。
      setPendingApprovals([])
      commit(next)
      // 摘要和「已经覆盖到第几条」都只对原来那通对话成立。漏掉这两行，新会话会带着旧会话的摘要发出去 ——
      // 症状是「新建对话后它答上一个话题」；而且 `coveredMessages` 还停在上一个会话的计数上，新会话前几条消息会被整个跳过。
      setSummary(null)
      setCoveredMessages(0)
      setState({ phase: "idle" })
    },
    [abortActiveRun, commit]
  )

  /**
   * 只保留前 `count` 条消息，后面的丢掉。唯一用途是**重试**：不截断而只是再 append 一遍，列表里就出现两条一模一样
   * 的提问，上一条失败的助手回复也会留在中间，下一轮拼历史时模型会看见一个空回复。
   * `turnsRef` 是同步更新的，所以紧跟其后的 `sendStream` 读到的是截断后的列表。
   */
  const rewindTo = useCallback(
    (count: number) => {
      controllerRef.current?.abort()
      setPendingApprovals([])
      const next = turnsRef.current.slice(0, Math.max(0, count))
      commit(next)
      // 被截掉的那段可能正是摘要的来源，也可能把发送窗口切在中间；两个值都只对「原来那个列表」成立，
      // 所以退回到「整份历史都还在 `turns` 里」的状态重来一次：宁可多发几条原文，也不要带着对不上的摘要去问。
      setSummary(null)
      setCoveredMessages(0)
      setState({ phase: "idle" })
    },
    [commit]
  )

  /**
   * 待办面板要显示的那份清单。**从 `turns` 派生，不另存一份 state**：清单本来就跟着助手消息走（`meta.todos`，
   * 已经落库），派生之后刷新能复原、清空会话自动消失、`rewindTo` 截掉的轮次不会留下幽灵条目。
   * 取**最后一条带清单的助手消息**，哪怕它已经全部做完：面板自己会在全做完时收起，点开仍能看到这一轮做过什么。
   */
  const todos = useMemo(() => {
    for (let index = turns.length - 1; index >= 0; index -= 1) {
      const items = turns[index]?.meta?.todos
      if (items && items.length > 0) {
        return items
      }
    }
    return EMPTY_TODOS
  }, [turns])

  return {
    state,
    turns,
    todos,
    /** 这通对话的早期历史摘要（被压缩掉那部分的替身）：界面目前只有 `meta.compactions` 那个角标，留给排查与将来的"查看摘要"入口。 */
    summary,
    pendingApprovals,
    answeringId,
    answerApproval,
    busy: state.phase === "sending" || state.phase === "streaming",
    streaming: state.phase === "streaming",
    sendStream,
    sendAgent,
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
  /** 早期历史摘要。字段语义见 `api.ts` 的 `ChatRequest`。 */
  context_summary?: string | null
}

/** 把任意异常收敛成 `ApiError`，顺带给出能直接显示的中文兜底文案。 */
function asApiError(error: unknown, fallback: string): ApiError {
  if (error instanceof ApiError) {
    return error
  }
  const message = error instanceof Error ? error.message : fallback
  return new ApiError("internal_error", message)
}

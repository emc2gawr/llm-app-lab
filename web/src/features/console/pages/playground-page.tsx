/**
 * 调试场：直接打 `/v1/chat/completions` 的只读调试台。
 *
 * 为什么需要它：`/v1/extract` 与各种模型参数在控制台里一直没有入口，
 * 每次验证只能 curl；这个页面把「选模型 → 填提示词 → 看原始结果」收在一处。
 *
 * 三条边界写在这里，免得以后被改坏：
 * 1. **每次发送都是真实调用**，会计入 `data/usage.sqlite3` 与账单 —— 页面上明写。
 * 2. **不经过聊天页的会话逻辑**：不落库、不带历史、不注入压缩摘要。它调的就是
 *    裸接口，否则「调试」两个字没意义。
 * 3. **原始请求体可见**：管理员页面，展示的是请求结构而不是密钥（密钥在后端）。
 *
 * 没做（后续可选）：`/v1/extract` 的第二个 tab；多轮历史；保存为用例。
 */

import { useEffect, useRef, useState } from "react"
import { LoaderCircleIcon, PlayIcon, SquareIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { PageHeader, Panel } from "@/features/console/console-ui"
import { messageOf } from "@/features/provider-form/utils"
import {
  ApiError,
  chatCompletion,
  fetchModels,
  streamChat,
  type ChatMessage,
  type ModelEntry,
  type Usage,
} from "@/lib/api"
import { formatInt } from "@/lib/format"

/** 一次调用的结果（与流式/非流式无关，两条路径都汇到这里）。 */
type Outcome = {
  text: string
  reasoning: string
  usage: Usage | null
  model: string | null
  requestId: string | null
  latencyMs: number
}

export function PlaygroundPage() {
  const [models, setModels] = useState<ModelEntry[]>([])
  const [model, setModel] = useState("")
  const [modelsError, setModelsError] = useState<string | null>(null)

  const [system, setSystem] = useState("")
  const [prompt, setPrompt] = useState("")
  const [temperature, setTemperature] = useState("0.7")
  const [maxTokens, setMaxTokens] = useState("")
  const [stream, setStream] = useState(true)

  const [running, setRunning] = useState(false)
  const [outcome, setOutcome] = useState<Outcome | null>(null)
  const [requestPreview, setRequestPreview] = useState("")
  const [error, setError] = useState<string | null>(null)

  const abortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    fetchModels(controller.signal)
      .then((response) => {
        setModels(response.data)
      })
      .catch((reason: unknown) => {
        if (reason instanceof ApiError && reason.code === "aborted") {
          return
        }
        setModelsError(messageOf(reason))
      })
    return () => {
      controller.abort()
    }
  }, [])

  // 离开页面就掐断还在跑的流：不掐的话回调会 setState 到已卸载的组件上。
  useEffect(() => () => abortRef.current?.abort(), [])

  function buildMessages(): ChatMessage[] {
    const result: ChatMessage[] = []
    const systemText = system.trim()
    if (systemText.length > 0) {
      result.push({ role: "system", content: systemText })
    }
    result.push({ role: "user", content: prompt.trim() })
    return result
  }

  async function send() {
    if (running || prompt.trim().length === 0) {
      return
    }
    const messages = buildMessages()
    const parsedTemperature = Number(temperature)
    const parsedMaxTokens = maxTokens.trim() === "" ? null : Number(maxTokens)
    // 非数字 / 负数都当「没填」：后端对 temperature 有 [0,2] 的夹取，但把 `NaN`
    // 序列化成 `null` 比让 Pydantic 回一个 422 更符合「调试台尽量宽容」的定位。
    const payload = {
      model: model === "" ? null : model,
      messages,
      temperature:
        Number.isFinite(parsedTemperature) && parsedTemperature >= 0
          ? parsedTemperature
          : undefined,
      max_tokens:
        parsedMaxTokens !== null && Number.isFinite(parsedMaxTokens) && parsedMaxTokens > 0
          ? Math.trunc(parsedMaxTokens)
          : null,
    }
    setRequestPreview(JSON.stringify({ ...payload, stream }, null, 2))
    setError(null)
    setOutcome({
      text: "",
      reasoning: "",
      usage: null,
      model: null,
      requestId: null,
      latencyMs: 0,
    })
    setRunning(true)
    const startedAt = performance.now()
    const controller = new AbortController()
    abortRef.current = controller
    try {
      if (stream) {
        const full = await streamChat({
          ...payload,
          signal: controller.signal,
          onStart: (requestId) => {
            setOutcome((current) =>
              current === null ? current : { ...current, requestId }
            )
          },
          onDelta: (text) => {
            setOutcome((current) =>
              current === null ? current : { ...current, text: current.text + text }
            )
          },
          onReasoning: (text) => {
            setOutcome((current) =>
              current === null
                ? current
                : { ...current, reasoning: current.reasoning + text }
            )
          },
          onUsage: (usage) => {
            setOutcome((current) =>
              current === null ? current : { ...current, usage }
            )
          },
          onModel: (name) => {
            setOutcome((current) =>
              current === null ? current : { ...current, model: name }
            )
          },
        })
        // 收尾用完整文本兜底：分片回调与最终值理论上一致，落一次不亏。
        setOutcome((current) =>
          current === null ? current : { ...current, text: full }
        )
      } else {
        const response = await chatCompletion(payload, controller.signal)
        setOutcome({
          text: response.choices[0]?.message.content ?? "",
          reasoning: "",
          usage: response.usage,
          model: response.model,
          requestId: response.id,
          latencyMs: performance.now() - startedAt,
        })
        return
      }
      setOutcome((current) =>
        current === null
          ? current
          : { ...current, latencyMs: performance.now() - startedAt }
      )
    } catch (reason) {
      if (reason instanceof ApiError && reason.code === "aborted") {
        return
      }
      setError(messageOf(reason))
    } finally {
      setRunning(false)
      abortRef.current = null
    }
  }

  function stop() {
    abortRef.current?.abort()
  }

  const usage = outcome?.usage ?? null

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PageHeader
        title="调试场"
        description="直接调 /v1/chat/completions。这里的每次发送都会真实计费，并进入用量与日志。"
      />

      <div className="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,340px)_minmax(0,1fr)]">
        <Panel title="参数" description="不选模型就用后端默认模型。">
          <div className="flex min-w-0 flex-col gap-3 p-4">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="playground-model">模型</Label>
              <select
                id="playground-model"
                value={model}
                onChange={(event) => {
                  setModel(event.target.value)
                }}
                className="border-input h-8 w-full rounded-md border bg-transparent px-2 text-[13px]"
              >
                <option value="">后端默认模型</option>
                {models.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.id}
                  </option>
                ))}
              </select>
              {modelsError === null ? null : (
                <p className="text-[11px] text-red-600 dark:text-red-400">{modelsError}</p>
              )}
            </div>

            <div className="flex flex-col gap-1.5">
              <Label htmlFor="playground-system">系统提示词</Label>
              <Textarea
                id="playground-system"
                value={system}
                onChange={(event) => {
                  setSystem(event.target.value)
                }}
                rows={3}
                placeholder="可选"
              />
            </div>

            <div className="flex flex-col gap-1.5">
              <Label htmlFor="playground-prompt">用户消息</Label>
              <Textarea
                id="playground-prompt"
                value={prompt}
                onChange={(event) => {
                  setPrompt(event.target.value)
                }}
                rows={5}
                placeholder="会真实发送给模型"
              />
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="playground-temperature">temperature</Label>
                <Input
                  id="playground-temperature"
                  type="number"
                  step="0.1"
                  min="0"
                  max="2"
                  value={temperature}
                  onChange={(event) => {
                    setTemperature(event.target.value)
                  }}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="playground-max-tokens">max_tokens</Label>
                <Input
                  id="playground-max-tokens"
                  type="number"
                  min="1"
                  placeholder="不填"
                  value={maxTokens}
                  onChange={(event) => {
                    setMaxTokens(event.target.value)
                  }}
                />
              </div>
            </div>

            <label className="flex items-center gap-2 text-[13px]">
              <input
                type="checkbox"
                checked={stream}
                onChange={(event) => {
                  setStream(event.target.checked)
                }}
                className="accent-foreground size-3.5"
              />
              流式输出
            </label>

            <div className="flex items-center gap-2">
              <Button
                type="button"
                onClick={() => {
                  void send()
                }}
                disabled={running || prompt.trim().length === 0}
              >
                <PlayIcon className="size-3.5" />
                发送
              </Button>
              {running ? (
                <Button type="button" variant="outline" onClick={stop}>
                  <SquareIcon className="size-3" />
                  停止
                </Button>
              ) : null}
              {running ? (
                <span className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
                  <LoaderCircleIcon className="size-3 animate-spin" />
                  等待上游…
                </span>
              ) : null}
            </div>
          </div>
        </Panel>

        <Panel title="结果" className="min-w-0">
          <div className="flex min-w-0 flex-col gap-3 p-4">
            {error === null ? null : (
              <p className="text-[12px] text-red-600 dark:text-red-400">{error}</p>
            )}

            {outcome === null ? (
              <p className="text-[12px] text-muted-foreground">还没有发送。</p>
            ) : (
              <>
                <div className="flex min-w-0 flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted-foreground">
                  <span>模型 {outcome.model ?? "—"}</span>
                  <span>
                    耗时{" "}
                    {outcome.latencyMs > 0
                      ? `${(outcome.latencyMs / 1000).toFixed(2)} s`
                      : "—"}
                  </span>
                  <span className="min-w-0 truncate">请求号 {outcome.requestId ?? "—"}</span>
                  {usage === null ? null : (
                    <span className="tabular-nums">
                      {formatInt(usage.prompt_tokens)} + {formatInt(usage.completion_tokens)}{" "}
                      token · ${usage.cost_usd.toFixed(6)}
                    </span>
                  )}
                </div>

                {outcome.reasoning.length === 0 ? null : (
                  <details className="text-[12px]">
                    <summary className="cursor-pointer text-muted-foreground">
                      思考过程（{formatInt(outcome.reasoning.length)} 字）
                    </summary>
                    <p className="mt-1.5 max-h-56 overflow-y-auto border-l-2 border-border/60 pl-3 leading-relaxed whitespace-pre-wrap text-muted-foreground/80">
                      {outcome.reasoning}
                    </p>
                  </details>
                )}

                <div className="min-h-24 text-[13.5px] leading-relaxed whitespace-pre-wrap">
                  {outcome.text}
                  {running ? <span className="text-muted-foreground">▍</span> : null}
                </div>
              </>
            )}

            <details className="text-[11px]">
              <summary className="cursor-pointer text-muted-foreground">请求体</summary>
              <pre className="bg-foreground/[0.04] mt-2 overflow-x-auto rounded-md p-2 leading-relaxed">
                {requestPreview === "" ? "（还没发送）" : requestPreview}
              </pre>
            </details>
          </div>
        </Panel>
      </div>
    </div>
  )
}

/**
 * 渠道连通性测试：直接打 `POST /v1/chat/completions`，不新增后端端点，测的就是「聊天到底能不能用」。
 * 代价是这次调用计入用量；且必须核对 `response.provider` —— FallbackChain 会自动换渠道，只看 200 会替死渠道背书。
 * 整个文件是懒加载的独立 chunk：Sheet 外壳与状态机不该进控制台入口 bundle。
 */

import { type ReactNode, useEffect, useState } from "react"
import { LoaderCircleIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { StatPill, StatPillRow } from "@/features/console/console-blocks"
import { messageOf } from "@/features/provider-form/utils"
import { SettingsNote } from "@/features/settings/settings-chrome"
import {
  chatCompletion,
  type ChatCompletionResponse,
  type ProviderPublic,
} from "@/lib/api"

/** 只给模型说一句话的空间：能证明链路通，又不会真的花掉一笔可观的 token。 */
const TEST_MAX_TOKENS = 16
/** 回复只露一小段：这是连通性测试，不是聊天记录。 */
const REPLY_PREVIEW = 240

type ProbeState =
  | { phase: "running" }
  | { phase: "ok"; elapsedMs: number; response: ChatCompletionResponse }
  | { phase: "failed"; message: string }

export function ProviderTestSheet({
  provider,
  onOpenChange,
}: {
  provider: ProviderPublic
  onOpenChange: (open: boolean) => void
}) {
  const model = provider.models[0] ?? ""
  const apiModel = model === "" ? "" : `${provider.id}/${model}`

  // 初始就是 running：打开即测，避免在 effect 里同步 setState 置 loading（set-state-in-effect 会报）。
  const [state, setState] = useState<ProbeState>({ phase: "running" })
  // 重新测试用：每次点按钮 +1，effect 看到变化就再跑一次。
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    if (apiModel === "") {
      return
    }
    let cancelled = false
    const started = performance.now()
    void chatCompletion({
      messages: [{ role: "user", content: "ping" }],
      model: apiModel,
      max_tokens: TEST_MAX_TOKENS,
      temperature: 0,
      // 连通性测试只关心「叫得应」：推理模型的思考会吃光 16 token，正文空白看起来像渠道坏了。
      thinking: false,
    })
      .then((response) => {
        if (cancelled) {
          return
        }
        setState({
          phase: "ok",
          elapsedMs: Math.round(performance.now() - started),
          response,
        })
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        setState({ phase: "failed", message: messageOf(error) })
      })
    return () => {
      cancelled = true
    }
  }, [apiModel, attempt])

  const answeredBy =
    state.phase === "ok" ? `${state.response.provider}/${state.response.model}` : ""
  // 兜底判定：响应里的应答方不是这家渠道，就说明这次 200 是别家给的。
  const fellBack = answeredBy !== "" && state.phase === "ok" && state.response.provider !== provider.id

  return (
    <Sheet open onOpenChange={onOpenChange}>
      <SheetContent side="right" className="gap-0 p-0 sm:max-w-md">
        <SheetHeader>
          <SheetTitle>测试渠道 · {provider.label}</SheetTitle>
          <SheetDescription>
            {apiModel === "" ? "还没有模型" : "会真实发送一次请求，并计入用量。"}
          </SheetDescription>
        </SheetHeader>

        <div className="flex min-w-0 flex-1 flex-col gap-4 overflow-y-auto px-4 pb-4">
          {apiModel === "" ? (
            <SettingsNote tone="warning">
              没有可用模型
            </SettingsNote>
          ) : null}

          {state.phase === "running" ? (
            <p className="flex items-center gap-2 text-[13px] text-muted-foreground">
              <LoaderCircleIcon className="size-3.5 animate-spin" />
              正在请求…
            </p>
          ) : null}

          {state.phase === "failed" ? (
            <Notice tone="danger" title="这次没测通">
              {state.message}
              <br />
              先确认地址和密钥是否正确，再点「重新测试」。
            </Notice>
          ) : null}

          {state.phase === "ok" ? (
            <>
              <StatPillRow>
                <StatPill
                  label="结果"
                  value={fellBack ? "兜底" : "连通"}
                  tone={fellBack ? "danger" : "muted"}
                />
                <StatPill label="耗时" value={`${String(state.elapsedMs)} ms`} />
                <StatPill
                  label="token"
                  value={String(state.response.usage.total_tokens)}
                />
              </StatPillRow>

              {fellBack ? (
                <Notice tone="warning" title="这家本身没有应答">
                  这次由 {answeredBy} 应答，这家没有回话。
                </Notice>
              ) : (
                <p className="text-[11px] text-muted-foreground">
                  实际应答：{answeredBy}
                </p>
              )}

              <div className="flex min-w-0 flex-col gap-1.5 rounded-lg border border-border/60 p-3">
                <p className="text-[11px] text-muted-foreground">
                  返回内容
                </p>
                <pre className="m-0 max-w-full whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-muted-foreground">
                  {replyPreview(state.response)}
                </pre>
              </div>
            </>
          ) : null}

        </div>

        <SheetFooter className="flex-row items-center justify-end gap-2 border-t border-border/60 px-5 py-3">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="text-muted-foreground"
            onClick={() => {
              onOpenChange(false)
            }}
          >
            关闭
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={apiModel === "" || state.phase === "running"}
            className="bg-foreground text-background hover:bg-foreground/90"
            onClick={() => {
              setState({ phase: "running" })
              setAttempt((current) => current + 1)
            }}
          >
            {state.phase === "running" ? "测试中…" : "重新测试"}
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  )
}

function replyPreview(response: ChatCompletionResponse): string {
  const text = response.choices[0]?.message.content.trim() ?? ""
  if (text === "") {
    return "（空）"
  }
  return text.length > REPLY_PREVIEW ? `${text.slice(0, REPLY_PREVIEW)}…` : text
}

/** 结果提示块：`SettingsNote` 撑不出「标题 + 正文」，失败时一行红字会像描述的一部分。 */
function Notice({
  tone,
  title,
  children,
}: {
  tone: "warning" | "danger"
  title: string
  children: ReactNode
}) {
  const palette =
    tone === "danger"
      ? "border-red-500/30 bg-red-500/[0.06]"
      : "border-amber-500/30 bg-amber-500/[0.06]"
  const heading =
    tone === "danger"
      ? "text-red-600 dark:text-red-400"
      : "text-amber-600 dark:text-amber-400"
  return (
    <div className={`rounded-lg border p-3 ${palette}`}>
      <p className={`text-[12px] font-medium ${heading}`}>{title}</p>
      <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
        {children}
      </p>
    </div>
  )
}

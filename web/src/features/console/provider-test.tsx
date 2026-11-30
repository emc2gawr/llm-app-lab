/**
 * 渠道连通性测试（P2 · T7 · 决策 E1）。
 *
 * **直接打 `POST /v1/chat/completions`，不新增后端端点**。为什么这样更好：
 * 这条路径经过了聊天页完全相同的一段（渠道解析 → 协议适配 → 上游调用 →
 * 计量记账），所以它测出来的就是「聊天到底能不能用」。单独加一个
 * `/admin/providers/{id}/test` 只会测到「地址通不通」，还得维护第二套
 * 请求构造与错误映射，OpenAPI 也会从 32/43 扩面 —— 决策 e 明确否掉了。
 *
 * 代价是**这次调用计入用量**（真的走账本），所以界面里明写这一点，且只测
 * 第一个模型、`max_tokens` 取很小、不提供批量测试。
 *
 * 模型 id 用 `{provider.id}/{模型}`：与 `/v1/models` 给的 id 同构
 * （`owned_by/model`），聊天页选的也是这份。
 *
 * **必须核对应答方**：`/v1/chat/completions` 走的是 `FallbackChain`（
 * `src/lab/core/router.py`），点名的渠道挂了会**自动换到别家**并把响应里的
 * `model`/`provider` 改写成实际应答的那一对。如果只看 HTTP 200 就报「连通」，
 * 这一页会替一台已经死掉的渠道背书 —— 所以下面拿 `response.provider` 与
 * `provider.id` 对比，不一致就明确说「被兜底了」。
 *
 * 整个文件是懒加载的独立 chunk：测试面板里的 Sheet 外壳与状态机不该进
 * 控制台入口 bundle。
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

  // 初始就是 running：打开即测。避免「effect 里同步 setState 置 loading」
  // （oxlint 的 react-hooks/set-state-in-effect 会报）。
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
            {apiModel === ""
              ? "这家还没有模型目录，先补上模型才能测。"
              : `真实调用 POST /v1/chat/completions，模型 ${apiModel}。这次调用会计入用量。`}
          </SheetDescription>
        </SheetHeader>

        <div className="flex min-w-0 flex-1 flex-col gap-4 overflow-y-auto px-4 pb-4">
          {apiModel === "" ? (
            <SettingsNote tone="warning">
              没有可用模型：先在「模型目录」里获取或手填至少一个模型，再回来测。
            </SettingsNote>
          ) : null}

          {state.phase === "running" ? (
            <p className="flex items-center gap-2 text-[13px] text-muted-foreground">
              <LoaderCircleIcon className="size-3.5 animate-spin" />
              正在请求上游…（最长等 30 秒）
            </p>
          ) : null}

          {state.phase === "failed" ? (
            <Notice tone="danger" title="这次没测通">
              {state.message}
              <br />
              先确认这家上游在跑、地址带没带 <code>/v1</code>、密钥对不对；点「重新测试」再试一次。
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
                  请求被降级到了别家（实际应答 {answeredBy}）。聊天链路因为有
                  fallback 才没失败，但这条渠道现在用不了。
                </Notice>
              ) : (
                <p className="text-[11px] text-muted-foreground">
                  实际应答：{answeredBy}
                </p>
              )}

              <div className="flex min-w-0 flex-col gap-1.5 rounded-lg border border-border/60 p-3">
                <p className="text-[11px] text-muted-foreground">
                  上游返回的正文（截取前 {REPLY_PREVIEW} 字）
                </p>
                <pre className="m-0 max-w-full whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-muted-foreground">
                  {replyPreview(state.response)}
                </pre>
              </div>
            </>
          ) : null}

          <p className="mt-auto text-[11px] leading-relaxed text-muted-foreground">
            只测这一家的第一个模型；不批量、不改配置。测试失败不影响渠道本身，
            失败原因照常量显示（401 = 密钥不对，404 = 模型不存在，超时 = 网络或上游太慢）。
          </p>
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
    return "（上游返回了空正文）"
  }
  return text.length > REPLY_PREVIEW ? `${text.slice(0, REPLY_PREVIEW)}…` : text
}

/**
 * 结果提示块。
 *
 * 不用 `SettingsNote`：那个组件是给设置页的说明文字用的，在抽屉里撑不出
 * 「标题 + 正文」的层次 —— 失败时一行红字贴在描述下面，容易被当成描述的一部分。
 */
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

import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react"

import { paper } from "@/components/assistant-ui/elements/surfaces"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  ApiError,
  TOKEN_CHALLENGE_EVENT,
  fetchHealth,
  fetchUsage,
  getApiToken,
  hasApiToken,
  setApiToken,
} from "@/lib/api"
import { cn } from "@/lib/utils"

type Phase = "checking" | "locked" | "open"

/**
 * 控制台的令牌门。
 *
 * 三种状态（对应 W6.5 后端的三种 `API_TOKEN` 配置）：
 *
 * 1. **没配 token** → 不设门，直接放行。这是"老用户升级后什么都不用改"的延续：
 *    聊天页在没开鉴权时也从不提令牌。
 * 2. **配了 token、浏览器里没有** → 一门一输入框，输入后先**真调一次受保护接口**
 *    （`/admin/usage`）再放行。只校验输入框非空是不够的：错令牌存进去以后，
 *    每个页面都会各自 401，用户看到的是七页一起坏掉。
 * 3. **已经放行但令牌失效/被换掉** → 任何 `/admin/*` 的 401 都会让 `request()`
 *    广播 `TOKEN_CHALLENGE_EVENT`，这里退回门。P1 之后有几十个调用点，逐个写
 *    `catch` 一定漏；广播只写一处。
 *
 * 令牌存 `lab.apiToken`（与聊天页同一把钥匙，C1：不做运行期 store、不做登录页），
 * 所以在这里输入过之后，聊天页的设置 → 令牌分区也是同一个值。
 */
export function TokenGate({ children }: { children: ReactNode }) {
  const [phase, setPhase] = useState<Phase>("checking")
  const [draft, setDraft] = useState("")
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  useEffect(() => {
    let cancelled = false
    void fetchHealth()
      .then((health) => {
        if (cancelled) {
          return
        }
        setPhase(health.auth_required && !hasApiToken() ? "locked" : "open")
      })
      .catch(() => {
        // 连不上后端时不锁人：控制台本来就要靠各页自己显示"后端不可达"，
        // 而一个输什么都不对的门会把可诊断的故障变成"密码忘了"。
        if (!cancelled) {
          setPhase("open")
        }
      })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    const onChallenge = () => {
      setPhase("locked")
    }
    window.addEventListener(TOKEN_CHALLENGE_EVENT, onChallenge)
    return () => {
      window.removeEventListener(TOKEN_CHALLENGE_EVENT, onChallenge)
    }
  }, [])

  const submit = useCallback(
    async (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault()
      const token = draft.trim()
      if (token === "") {
        setError("请输入令牌")
        return
      }

      const previous = getApiToken()
      setSubmitting(true)
      setError(null)
      // 先写进去再验证：`request()` 的 `authHeaders()` 读的就是 storage，
      // 不先写就没法用它自己带 token 去试。
      setApiToken(token)
      try {
        await fetchUsage()
        setDraft("")
        setPhase("open")
      } catch (cause) {
        // 错令牌不能留在 storage 里：留着的话下一次刷新又会以为"已经有钥匙"，
        // 然后第一页请求 401 再弹门，来回闪。
        setApiToken(previous)
        setError(
          cause instanceof ApiError && cause.code === "unauthorized"
            ? "令牌不正确"
            : "无法验证令牌：连不上后端"
        )
      } finally {
        setSubmitting(false)
      }
    },
    [draft]
  )

  if (phase === "open") {
    return <>{children}</>
  }

  return (
    <div className="grid min-h-svh place-items-center bg-background px-6">
      <section className={cn(paper, "w-full max-w-sm rounded-2xl")}>
        <div className="px-4 pt-3.5">
          <h1 className="font-medium text-[15px] tracking-tight">需要访问令牌</h1>
          <p className="pt-1 text-muted-foreground text-xs">
            这个服务开了 `API_TOKEN` 鉴权，先验证一次再进控制台。
          </p>
        </div>

        {phase === "checking" ? (
          <p className="px-4 pt-3 pb-4 text-[13px] text-muted-foreground">
            正在确认后端是否要求鉴权…
          </p>
        ) : (
          <form
            className="px-4 pt-3 pb-4"
            onSubmit={(event) => {
              void submit(event)
            }}
          >
            <Label className="text-[13px]" htmlFor="console-token">
              访问令牌
            </Label>
            <Input
              // eslint-disable-next-line jsx-a11y/no-autofocus -- 全屏只有这一个可操作元素
              autoFocus
              className="mt-1.5"
              id="console-token"
              onChange={(event) => {
                setDraft(event.target.value)
                setError(null)
              }}
              placeholder="API_TOKEN"
              type="password"
              value={draft}
            />
            {error === null ? null : (
              <p className="pt-2 text-destructive text-xs">{error}</p>
            )}
            <Button className="mt-3 w-full" disabled={submitting} size="sm" type="submit">
              {submitting ? "验证中…" : "进入控制台"}
            </Button>
            <p className="pt-2.5 text-[11px] text-muted-foreground leading-relaxed">
              令牌只存在这台浏览器的 localStorage（`lab.apiToken`），和聊天页共用同一个。
              服务端比对的是它启动时读到的 `.env` 里的 `API_TOKEN`。
            </p>
          </form>
        )}
      </section>
    </div>
  )
}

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
 * 控制台令牌门：未验证通过时不挂载 `children`，避免各页各自发请求、各自 401。
 * 输入后先真调一次受保护接口（`/admin/usage`）再放行；任何 `/admin/*` 的 401 经
 * `TOKEN_CHALLENGE_EVENT` 退回门。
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
        // 连不上后端时不锁人：让各页自己显示"后端不可达"，别把故障变成"密码忘了"。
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
      // 先写进 storage 再验证：`request()` 的 `authHeaders()` 读的就是它。
      setApiToken(token)
      try {
        await fetchUsage()
        setDraft("")
        setPhase("open")
      } catch (cause) {
        // 错令牌不能留在 storage：否则下次刷新误以为已有钥匙，401 后弹门来回闪。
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
            这个服务设置了访问令牌，请先输入再进入控制台。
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
          </form>
        )}
      </section>
    </div>
  )
}

/** 「MCP 服务器」页的数据层：写操作也在这里（失败属于整张列表）；探测结果不进 state，由行自己持有。 */

import { useCallback, useEffect, useState } from "react"
import { toast } from "sonner"

import { useAppState } from "@/lib/app-state"
import {
  ApiError,
  createMcpServer,
  deleteMcpServer,
  fetchMcpServers,
  updateMcpServer,
  type McpServerInput,
  type McpServerListResponse,
} from "@/lib/api"

export type McpServersState =
  | { phase: "loading" }
  | { phase: "ready"; data: McpServerListResponse }
  | { phase: "error"; error: ApiError }

export function useMcpServers() {
  const { token } = useAppState()
  const [state, setState] = useState<McpServersState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)
  /** 正在写的那一台的 id（或 `"__create__"`）。用来禁用按钮、防止连点。 */
  const [busyId, setBusyId] = useState<string | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false

    fetchMcpServers(controller.signal)
      .then((data) => {
        if (!cancelled) {
          setState({ phase: "ready", data })
        }
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return
        }
        if (error instanceof ApiError && error.code === "aborted") {
          return
        }
        setState({
          phase: "error",
          error:
            error instanceof ApiError
              ? error
              : new ApiError("network_error", "无法连接到后端服务"),
        })
      })

    return () => {
      cancelled = true
      controller.abort()
    }
    // token 变化要重拉：先填令牌再打开这一页时，第一次请求必然是 401。
  }, [nonce, token])

  const refresh = useCallback(() => {
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

/** 写操作统一走这里：成功不 toast；`reload_error` 单独 toast（配置已落盘但连接没换）；`refresh()` 放 finally。 */
  const run = useCallback(
    async (
      id: string,
      action: () => Promise<{ reload_error: string | null } | void>,
      failure: string
    ): Promise<boolean> => {
      setBusyId(id)
      try {
        const result = await action()
        const reloadError = result && "reload_error" in result ? result.reload_error : null
        if (reloadError) {
          toast.error("配置已保存，但重新加载没成功", {
            description: `${reloadError}。改动在下次启动后生效。`,
          })
        }
        return true
      } catch (error: unknown) {
        toast.error(failure, {
          description:
            error instanceof ApiError
              ? error.displayMessage
              : "无法连接到后端服务",
        })
        return false
      } finally {
        setBusyId(null)
        refresh()
      }
    },
    [refresh]
  )

  const create = useCallback(
    (input: McpServerInput & { id: string }) =>
      run("__create__", () => createMcpServer(input), "新建 MCP 服务器失败"),
    [run]
  )

  const update = useCallback(
    (id: string, input: McpServerInput) =>
      run(id, () => updateMcpServer(id, input), "保存 MCP 服务器失败"),
    [run]
  )

  const remove = useCallback(
    (id: string) => run(id, () => deleteMcpServer(id), "删除 MCP 服务器失败"),
    [run]
  )

  return { state, refresh, busyId, create, update, remove }
}

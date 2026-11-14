/**
 * 设置抽屉里「MCP 服务器」页的数据层。
 *
 * 结构与 `use-providers.ts` 一致，只有一处不同：**写操作也放在这里**。
 *
 * 提供商页是「表单自己发请求、发完 call refresh()」，因为它只有一条记录要
 * 编辑，字段级错误必须显示在字段旁边。MCP 页是一张列表 —— 新建/修改/删除
 * 都是对整张列表的操作，失败信息属于这一页而不是某个输入框；如果让每一行
 * 自己持 state，删完一行之后列表要重新拉，而"谁在删"这件事会散在 N 个地方。
 *
 * 探测（probe）刻意**不放进这个 hook 的 state**：它的结果只对那一行有意义，
 * 而且会覆盖成"上次探测过"的样子 —— 探测到 16 个工具，重启后照样是 16 个，
 * 用户会以为那是实时状态。探测结果由行自己持（`useState`），刷新列表即丢。
 */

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

export type UseMcpServersOptions = {
  /**
   * 是否现在就去拉列表。默认 `true`（设置抽屉里的面板要立刻有数据）。
   *
   * 侧栏设置菜单传 `false`，只在菜单展开时才拉：它是常驻组件，挂载即请求
   * 会让每次进页面都多发一个 `GET /admin/mcp-servers`，而绝大多数会话里
   * 用户根本没打开过那个菜单。
   */
  enabled?: boolean
}

export function useMcpServers({ enabled = true }: UseMcpServersOptions = {}) {
  const { token } = useAppState()
  const [state, setState] = useState<McpServersState>({ phase: "loading" })
  const [nonce, setNonce] = useState(0)
  /** 正在写的那一台的 id（或 `"__create__"`）。用来禁用按钮、防止连点。 */
  const [busyId, setBusyId] = useState<string | null>(null)

  useEffect(() => {
    if (!enabled) {
      return
    }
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
    // `enabled` 从 false 翻成 true 时也要重跑 —— 那是菜单第一次展开。
  }, [nonce, token, enabled])

  const refresh = useCallback(() => {
    setState({ phase: "loading" })
    setNonce((current) => current + 1)
  }, [])

  /**
   * 写操作统一走这里。
   *
   * 三个决定：
   * 1. **成功时不 toast** —— 行内能看到结果（新行出现、状态文字变了），再弹
   *    一句"保存成功"是关于用户自己刚做完的动作复述。
   * 2. **`reload_error` 单独 toast** —— 配置已经落盘了，但运行中的连接没换过来，
   *    这是必须说出来的：用户会立刻去对话里试，然后发现新加的工具不在。
   * 3. **`refresh()` 在 finally 里** —— reload 失败时列表也要重拉，否则界面上
   *    那台新服务器不出现，用户会以为没保存上。
   */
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

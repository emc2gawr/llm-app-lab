/**
 * 「显示思考过程」这个开关，存在 localStorage 里。
 *
 * 为什么不用 Context：对话页已经有一层 `ChatWorkspaceProvider`，而这里只是
 * 一个布尔值、两处读取（输入区的开关按钮、每条回答的思考区块）。再套一层
 * Context 会让「谁提供、谁消费」变成需要翻文件才能回答的问题；模块级的
 * 外部 store 加 `useSyncExternalStore` 足够，且刷新后状态还在。
 *
 * 默认**关闭**：大多数人只关心回答，思考过程默认展开会显得吵。
 */

import { useSyncExternalStore } from "react"

const STORAGE_KEY = "lab.chat.showReasoning"

const listeners = new Set<() => void>()
let cached: boolean | null = null

function read(): boolean {
  if (cached !== null) {
    return cached
  }
  try {
    cached = window.localStorage.getItem(STORAGE_KEY) === "1"
  } catch {
    // 隐私模式下 localStorage 会抛错：当作关闭，别让整页崩掉。
    cached = false
  }
  return cached
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function useShowReasoning(): boolean {
  // 服务端渲染时没有 localStorage，固定 false；本应用是纯客户端渲染。
  return useSyncExternalStore(subscribe, read, () => false)
}

export function toggleShowReasoning(): void {
  cached = !read()
  try {
    window.localStorage.setItem(STORAGE_KEY, cached ? "1" : "0")
  } catch {
    // 存不下就只在本次会话内生效。
  }
  for (const listener of listeners) {
    listener()
  }
}

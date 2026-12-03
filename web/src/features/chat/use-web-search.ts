/**
 * 「先搜网页再回答」开关：localStorage `lab.chat.webSearch`，默认关闭；打开时请求带 `web_search: true`。
 */

import { useSyncExternalStore } from "react"

const STORAGE_KEY = "lab.chat.webSearch"

const listeners = new Set<() => void>()
let cached: boolean | null = null

function read(): boolean {
  if (cached !== null) {
    return cached
  }
  try {
    cached = window.localStorage.getItem(STORAGE_KEY) === "1"
  } catch {
    // 隐私模式下 localStorage 会抛错：当作关闭（搜索要打外部接口，不该默认开）。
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

/** 发请求时读一次：打开就带 `web_search: true`。 */
export function readWebSearch(): boolean {
  return read()
}

export function useWebSearch(): boolean {
  // 本应用是纯客户端渲染；这个 `false` 只是给 React 一个初始快照。
  return useSyncExternalStore(subscribe, read, () => false)
}

export function toggleWebSearch(): void {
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

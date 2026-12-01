/**
 * 「让模型思考」开关：localStorage `lab.chat.thinking`，默认打开；关掉时请求带 `thinking: false`。
 */

import { useSyncExternalStore } from "react"

const STORAGE_KEY = "lab.chat.thinking"

const listeners = new Set<() => void>()
let cached: boolean | null = null

function read(): boolean {
  if (cached !== null) {
    return cached
  }
  try {
    cached = window.localStorage.getItem(STORAGE_KEY) !== "0"
  } catch {
    // 隐私模式下 localStorage 会抛错：当作打开（与厂商默认一致）。
    cached = true
  }
  return cached
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** 发请求时读一次：关掉就带 `thinking: false`。 */
export function readThinking(): boolean {
  return read()
}

export function useThinking(): boolean {
  // 本应用是纯客户端渲染；这个 `true` 只是给 React 一个初始快照。
  return useSyncExternalStore(subscribe, read, () => true)
}

export function toggleThinking(): void {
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

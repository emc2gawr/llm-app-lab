/**
 * 「让模型思考」这个开关：存在 localStorage 里，两个地方读（输入区的按钮、
 * 每条回答的思考块）。
 *
 * 关掉不只是不显示思考 —— 请求里会带 `thinking: false`，让上游**别**思考。
 * 推理模型想一遍要多花 0.5–1.5 秒和几十上百 token，问一句「今天几号」
 * 不值得付这份钱。
 *
 * 默认**打开**：不表态就让厂商按默认走（推理模型默认就在思考），
 * 与加这个开关之前的行为一致。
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

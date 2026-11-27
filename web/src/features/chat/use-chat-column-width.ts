/**
 * 聊天列的宽度：可拖动、可记住。
 *
 * ## 为什么不再写死 36rem
 *
 * 36rem（576px）是按「一行约 60 个汉字，眼睛不用来回找行首」定的。但它对两类
 * 场景都不合适：宽屏上想一屏看完长表格 / 长代码的人要反复横向滚，小笔记本上
 * 576 又几乎贴着两侧留白。所以宽度变成**跟着这台浏览器记住的偏好**：默认还是
 * 576，拖到多少下次打开还是多少。
 *
 * ## 拖一侧，两侧一起动
 *
 * 列是居中（`mx-auto`）的，把右边界往外拖 d，总宽要加 2d（左边界同时往外让
 * d）。乘 2 不是为了「更灵敏」，而是为了让**被拖的那条线跟着指针走**：只加 d
 * 的话指针会跑得比线快一倍，手感是错的。
 *
 * ## 「想要的宽度」和「能显示的宽度」是两件事
 *
 * 存下来的是意图（`preference`），显示的是 `resolveChatColumnWidth(意图, 容器宽)`
 * 现算的。这样窗口变窄时列跟着变窄，但用户当初拖到 900 的意图不会被永久改写
 * 成 600 —— 窗口再拉宽，列自己就回去了。
 */

import { useCallback, useRef, useState } from "react"
import type { PointerEvent } from "react"

/**
 * 下限：原来写死的 576px 太窄，收紧一点给「专心读一段话」留个位置。
 * 再窄正文就开始频繁换行了。
 */
export const CHAT_COLUMN_MIN = 480
/**
 * 上限。比原定的 1024 放开得多：1024 在 27 寸屏上看着还是「一条细缝」，
 * 而想一屏对齐看表格 / 长代码的人确实需要更宽。1440 是「再宽就真的读不下去」
 * 那条线，不是窗口极限 —— 窗口装不下时按容器裁（见 `resolveChatColumnWidth`）。
 */
export const CHAT_COLUMN_MAX = 1440
/** 两侧手柄和页面留白要占掉的横向空间。 */
const CHAT_COLUMN_EDGE_BUDGET = 64
/** 键盘方向键一次调多少。 */
const CHAT_COLUMN_STEP = 32
const CHAT_COLUMN_STORAGE_KEY = "lab.chatColumnWidth"

export type ChatColumnSide = "left" | "right"

/** 读上次拖到的宽度。隐私模式下 `localStorage` 会抛，那时当没存过。 */
function readStoredWidth(): number | null {
  try {
    const raw = window.localStorage.getItem(CHAT_COLUMN_STORAGE_KEY)
    if (raw === null) {
      return null
    }
    const value = Number(raw)
    return Number.isFinite(value) && value > 0 ? value : null
  } catch {
    return null
  }
}

function writeStoredWidth(width: number): void {
  try {
    window.localStorage.setItem(CHAT_COLUMN_STORAGE_KEY, `${Math.round(width)}`)
  } catch {
    // 写不进去就只当这次打开有效，照样能用。
  }
}

/** 意图本身的上限：只受常量约束，不受当前窗口约束。 */
function capPreference(width: number): number {
  return Math.round(Math.min(Math.max(width, CHAT_COLUMN_MIN), CHAT_COLUMN_MAX))
}

/**
 * 把意图解成这一刻能显示的宽度。
 *
 * `available` 为 0 表示还没量到（首帧）：这时只按常量 clamp，不按容器裁 ——
 * 先按 576 渲染、量到之后修正，比首帧先闪一版全宽好。
 */
export function resolveChatColumnWidth(
  preference: number | null,
  available: number
): number {
  const wanted = capPreference(preference ?? CHAT_COLUMN_MIN)
  if (available <= 0) {
    return wanted
  }
  const ceiling = Math.max(
    CHAT_COLUMN_MIN,
    Math.min(CHAT_COLUMN_MAX, available - CHAT_COLUMN_EDGE_BUDGET)
  )
  return Math.round(Math.min(wanted, ceiling, available))
}

/** 容器够宽才给手柄：窄屏上列本来就该占满，手柄会落在可见区外面。 */
export function canResizeChatColumn(available: number): boolean {
  return available >= CHAT_COLUMN_MIN + CHAT_COLUMN_EDGE_BUDGET
}

type DragState = {
  side: ChatColumnSide
  /** 按下时的指针 X，用来算位移。 */
  origin: number
  /** 按下时的显示宽度，本次拖动的起点。 */
  base: number
  /** 按下时的意图，被打断时要退回来。 */
  previous: number
  /** 这一下拖到的最后一个意图。落盘用它，不读 state —— 免得多一次渲染的时差。 */
  latest: number
  /** 指针真的动过没有。只点一下不落盘。 */
  moved: boolean
}

export type ChatColumn = {
  /**
   * 挂到最外层那块（`relative flex flex-col`）上，宽度按它量。
   *
   * 是回调 ref 而不是 `RefObject`：量宽度要开 `ResizeObserver`，回调 ref 的
   * 挂载/卸载时机正好是它该开该关的时机，比再配一个 `useEffect` 少一次同步。
   */
  measure: (node: HTMLDivElement | null) => void
  /** 这一刻实际显示的宽度（px）。 */
  width: number
  /** 容器宽到能放手柄（窄屏不显示）。 */
  canResize: boolean
  /** 正在拖哪一侧；`null` 表示没在拖。 */
  draggingSide: ChatColumnSide | null
  onPointerDown: (
    side: ChatColumnSide,
    event: PointerEvent<HTMLDivElement>
  ) => void
  onPointerMove: (event: PointerEvent<HTMLDivElement>) => void
  onPointerUp: (event: PointerEvent<HTMLDivElement>) => void
  /** 指针被系统收走（切窗口等）：退回按下时的宽度，不落盘。 */
  onPointerCancel: () => void
  /** 变宽 / 收窄（键盘用）。正数 = 更宽。 */
  grow: (steps: number) => void
  /** 回到默认宽度并落盘（双击手柄）。 */
  reset: () => void
}

export function useChatColumnWidth(): ChatColumn {
  const [preference, setPreference] = useState<number>(() =>
    capPreference(readStoredWidth() ?? CHAT_COLUMN_MIN)
  )
  const [available, setAvailable] = useState(0)
  const [draggingSide, setDraggingSide] = useState<ChatColumnSide | null>(null)
  const width = resolveChatColumnWidth(preference, available)
  const drag = useRef<DragState | null>(null)

  // 量容器宽：侧栏展开/收起、窗口缩放都会改它，所以要用 ResizeObserver
  // 而不是只监听 `resize` —— 侧栏折叠不触发 window resize。
  // 用回调 ref 承载观察器的生命周期：拿到节点就开、节点置 null 就关。
  // 另存一份节点宽度没用 —— `clientWidth` 是同步读的，VirtualDOM 里存不住。
  const observerRef = useRef<ResizeObserver | null>(null)
  const measure = useCallback((node: HTMLDivElement | null) => {
    observerRef.current?.disconnect()
    observerRef.current = null
    if (node === null) {
      return
    }
    const observer = new ResizeObserver(() => {
      setAvailable(node.clientWidth)
    })
    observer.observe(node)
    observerRef.current = observer
    setAvailable(node.clientWidth)
  }, [])

  const onPointerDown = useCallback(
    (side: ChatColumnSide, event: PointerEvent<HTMLDivElement>) => {
      if (event.button !== 0) {
        return
      }
      // 不拦这一下，拖动会顺带选中整页文字。
      event.preventDefault()
      event.currentTarget.setPointerCapture(event.pointerId)
      drag.current = {
        side,
        origin: event.clientX,
        base: width,
        previous: preference,
        latest: preference,
        moved: false,
      }
      setDraggingSide(side)
    },
    [preference, width]
  )

  const onPointerMove = useCallback((event: PointerEvent<HTMLDivElement>) => {
    const state = drag.current
    if (
      state === null ||
      !event.currentTarget.hasPointerCapture(event.pointerId)
    ) {
      return
    }
    const dx = event.clientX - state.origin
    if (dx !== 0) {
      state.moved = true
    }
    // 拖得比起点还小是正常的（用户想收窄），所以不判方向。
    const outward = state.side === "right" ? dx : -dx
    const next = capPreference(state.base + outward * 2)
    state.latest = next
    setPreference(next)
  }, [])

  const onPointerUp = useCallback((event: PointerEvent<HTMLDivElement>) => {
    const state = drag.current
    if (state === null) {
      return
    }
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
    drag.current = null
    setDraggingSide(null)
    // 只点一下、指针没动，就不能把「窗口挤出来的显示宽度」当成偏好写下去：
    // 否则窗口一窄，原本更宽的偏好就被小值永久覆盖。
    if (state.moved) {
      writeStoredWidth(state.latest)
    }
  }, [])

  const onPointerCancel = useCallback(() => {
    const state = drag.current
    drag.current = null
    setDraggingSide(null)
    // 被打断就退回按下时的宽度：拖动中途的中间值不该被记住。
    if (state !== null) {
      setPreference(state.previous)
    }
  }, [])

  const grow = useCallback(
    (steps: number) => {
      const next = capPreference(width + steps * CHAT_COLUMN_STEP)
      setPreference(next)
      writeStoredWidth(next)
    },
    [width]
  )

  const reset = useCallback(() => {
    setPreference(CHAT_COLUMN_MIN)
    writeStoredWidth(CHAT_COLUMN_MIN)
  }, [])

  return {
    measure,
    width,
    canResize: canResizeChatColumn(available),
    draggingSide,
    onPointerDown,
    onPointerMove,
    onPointerUp,
    onPointerCancel,
    grow,
    reset,
  }
}

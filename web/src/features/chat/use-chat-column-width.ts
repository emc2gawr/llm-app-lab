/**
 * 聊天列宽：可拖动、按浏览器记住；存的是用户意图，显示宽度按容器现算。
 */

import { useCallback, useRef, useState } from "react"
import type { PointerEvent } from "react"

  /** 下限：再窄正文就开始频繁换行。 */
export const CHAT_COLUMN_MIN = 480
/** 默认：问题气泡右对齐、答案带引用卡片，480 太窄读起来一直折行。 */
export const CHAT_COLUMN_DEFAULT = 840
  /** 上限：再宽就读不下去；装不下时按容器裁（见 `resolveChatColumnWidth`）。 */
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
 * 把意图解成这一刻能显示的宽度；`available` 为 0 表示还没量到，只按常量 clamp。
 */
export function resolveChatColumnWidth(
  preference: number | null,
  available: number
): number {
  const wanted = capPreference(preference ?? CHAT_COLUMN_DEFAULT)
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
   * 挂到最外层的 `relative flex flex-col` 上量宽度；用回调 ref 承载 ResizeObserver 生命周期。
   */
  measure: (node: HTMLDivElement | null) => void
  width: number
  canResize: boolean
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
    capPreference(readStoredWidth() ?? CHAT_COLUMN_DEFAULT)
  )
  const [available, setAvailable] = useState(0)
  const [draggingSide, setDraggingSide] = useState<ChatColumnSide | null>(null)
  const width = resolveChatColumnWidth(preference, available)
  const drag = useRef<DragState | null>(null)

  // 量容器宽用 ResizeObserver：侧栏折叠不触发 window resize。
  // 观察器生命周期挂在回调 ref 上：拿到节点就开、置 null 就关。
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
    // 列居中：拖一侧另一侧同时让，*2 是为了让被拖的那条线跟着指针走。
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
    // 只点一下不落盘：否则窗口一窄，更宽的偏好会被显示宽度永久覆盖。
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
    setPreference(CHAT_COLUMN_DEFAULT)
    writeStoredWidth(CHAT_COLUMN_DEFAULT)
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

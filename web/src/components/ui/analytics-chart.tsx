import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react"

import { cn } from "@/lib/utils"

/* 本文件拷自 cult-ui（MIT），相对上游只有四处改动：
 *   1. 硬编码 HEX 全部换成项目语义 token（--chart-1..5）
 *   2. 去掉入场动画（本项目规则：operational 页不做入场动画）
 *   3. 新增 formatValue / formatDate 两个可选 prop，用来接本项目的
 *      formatUsd / formatMs，并让 tooltip 标题显示「第 N 次」而不是日期
 *   4. 其余行为（悬停、pinned、渐变描边、连接圈）保持上游实现
 * 上游没有坐标轴刻度，所以调用方要在图外补一行文字给出最新/峰值。
 */

/* ═══════════════════════════════════════════════════════════════════════
 *  AnalyticsLineChart
 *  Vercel-style gradient line chart with floating tooltip cards.
 *
 *  Props:
 *   data            — { date: string, label: string, value: number }[]
 *   gradientStops   — { offset: string, color: string }[]
 *   dotColors       — string[] (per-index overrides)
 *   gridLines       — number  (default 5)
 *   height          — number  (viewBox height, default 280)
 *   pinnedIndices   — number[] (always-visible tooltip indices)
 *   valueLabel      — string  (unit shown in tooltip, default "clicks")
 * ═══════════════════════════════════════════════════════════════════════ */

export interface AnalyticsDataPoint {
  date: string
  label: string
  value: number
}

export interface AnalyticsGradientStop {
  offset: string
  color: string
}

const DEFAULT_DATA: AnalyticsDataPoint[] = [
  { date: "2023-09-10", label: "buy-it-now", value: 8420 },
  { date: "2023-10-15", label: "buy-it-now", value: 12_891 },
  { date: "2023-12-10", label: "buy-it-now", value: 21_291 },
  { date: "2024-01-20", label: "buy-it-now", value: 28_530 },
  { date: "2024-02-15", label: "buy-it-now", value: 30_102 },
  { date: "2024-03-10", label: "buy-it-now", value: 33_847 },
  { date: "2024-04-10", label: "buy-it-now", value: 40_171 },
]

/* 上游是一条橙→绿的装饰性色带。本项目主题是纯 neutral（--chart-1..5
 * 全是灰阶），所以这里换成灰阶渐变。取 chart-2..chart-4 而不是
 * chart-1..chart-5：两端那两个在浅色/深色底上分别会糊掉。 */
const DEFAULT_GRADIENT: AnalyticsGradientStop[] = [
  { offset: "0%", color: "var(--chart-2)" },
  { offset: "100%", color: "var(--chart-4)" },
]

/* 单个点没有「第几个」的语义，所有点同色即可 —— 上游是让点随位置渐变色，
 * 在一张只有一个序列的图上那只是装饰。 */
const PALETTE = ["var(--chart-2)"]

function dotColor(i: number, n: number, overrides?: string[]) {
  if (overrides?.[i]) {
    return overrides[i]
  }
  const t = n <= 1 ? 1 : i / (n - 1)
  return PALETTE[
    Math.min(Math.round(t * (PALETTE.length - 1)), PALETTE.length - 1)
  ]
}

function fmtDate(s: string) {
  return new Date(`${s}T00:00:00`).toLocaleDateString("en-US", {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: "numeric",
  })
}

function fmtNum(n: number) {
  return n.toLocaleString("en-US")
}

/* ── Easing ── */
const EASE_OUT = "cubic-bezier(0.23,1,0.32,1)"

/* ── Tooltip ────────────────────────────────────────────────────────── */
interface AnalyticsTooltipPoint extends AnalyticsDataPoint {
  x: number
  y: number
  formattedDate: string
  color: string
}

interface AnalyticsTooltipProps {
  point: AnalyticsTooltipPoint
  color: string
  px: number
  py: number
  side: "top" | "bottom"
  /**
   * 卡片从圆点朝哪一侧展开。
   *
   * 卡片是 `white-space: nowrap` 的绝对定位块，宽 160px 上下，固定挂在圆点
   * 一侧。如果永远朝同一侧展开，贴着图表右边缘那个点就会把卡片推出容器，
   * 撑大外层 `scrollWidth` —— 页面上表现为一条横向滚动条（窄屏尤其明显，
   * 因为卡片占掉了容器一半宽度）。所以按点在左半还是右半决定方向：
   * 左半的点朝右展开、右半的点朝左展开，卡片始终落在容器内侧。
   */
  expand: "left" | "right"
  valueLabel: string
  show: boolean
  /** 数值 + 单位整串格式化；给了就不再追加 valueLabel */
  formatValue?: (value: number) => string
  /** 标题格式化；上游是格式化日期，本项目用它显示「第 N 次」 */
  formatDate?: (raw: string) => string
  /** When true, stacks above pinned/static tooltip cards */
  isHovered?: boolean
}

function AnalyticsTooltip({
  point,
  color,
  px,
  py,
  side,
  expand,
  valueLabel,
  show,
  formatValue,
  formatDate,
  isHovered = false,
}: AnalyticsTooltipProps) {
  const isTop = side === "top" // card sits ABOVE the point
  const circR = 11 // connector circle outer radius
  const gap = 4 // space between circle edge and card

  // Anchor wrapper is centered exactly on the data point.
  // Everything else is positioned relative to this anchor.
  return (
    <div
      data-slot="analytics-tooltip"
      style={{
        position: "absolute",
        left: px,
        top: py,
        // Center the anchor on the data point
        transform: "translate(-50%, -50%)",
        pointerEvents: "none",
        opacity: show ? 1 : 0,
        filter: show ? "blur(0px)" : "blur(4px)",
        transition: `opacity 220ms ${EASE_OUT}, filter 220ms ${EASE_OUT}`,
        zIndex: isHovered ? 50 : 10,
      }}
    >
      {/* Connector circle — sits right on the data point (center of wrapper) */}
      <svg
        aria-hidden="true"
        focusable="false"
        height={circR * 2}
        style={{ display: "block" }}
        width={circR * 2}
      >
        <circle
          cx={circR}
          cy={circR}
          fill="var(--card)"
          r={circR - 0.5}
          stroke="var(--border)"
          strokeWidth="1"
        />
        <circle cx={circR} cy={circR} fill={color} r={4.5} />
      </svg>

      {/* Card — positioned absolutely above or below the circle */}
      <div
        data-slot="analytics-tooltip-card"
        style={{
          position: "absolute",
          whiteSpace: "nowrap",
          // Horizontal: the card grows inward, away from the chart edge.
          ...(expand === "right"
            ? { [isTop ? "bottom" : "top"]: circR * 2 + gap, left: -(circR + 2) }
            : { [isTop ? "bottom" : "top"]: circR * 2 + gap, right: -(circR + 2) }),
          background: "var(--card)",
          borderRadius: 10,
          padding: "9px 13px",
          border: "1px solid var(--border)",
          boxShadow: [
            "0 1px 2px -1px rgba(0,0,0,0.07)",
            "0 3px 8px 0 rgba(0,0,0,0.04)",
            "0 8px 20px -4px rgba(0,0,0,0.06)",
          ].join(","),
        }}
      >
        <div
          data-slot="analytics-tooltip-date"
          style={{
            fontSize: 11,
            fontWeight: 500,
            color: "var(--muted-foreground)",
            letterSpacing: "0.005em",
            lineHeight: 1,
            fontVariantNumeric: "tabular-nums",
          }}
        >
          {formatDate ? formatDate(point.date) : point.formattedDate}
        </div>
        <div
          data-slot="analytics-tooltip-value"
          style={{
            display: "flex",
            alignItems: "center",
            gap: 7,
            marginTop: 5,
          }}
        >
          <span
            style={{
              fontSize: 12,
              fontWeight: 500,
              color: "var(--foreground)",
              background: `color-mix(in srgb, ${color} 14%, transparent)`,
              padding: "1.5px 6px",
              borderRadius: 4,
              lineHeight: "19px",
            }}
          >
            {point.label}
          </span>
          <span
            style={{
              fontSize: 13,
              fontWeight: 500,
              color: "var(--muted-foreground)",
              fontVariantNumeric: "tabular-nums",
              lineHeight: "19px",
            }}
          >
            {formatValue
              ? formatValue(point.value)
              : `${fmtNum(point.value)} ${valueLabel}`}
          </span>
        </div>
      </div>
    </div>
  )
}

/* ── Chart ───────────────────────────────────────────────────────────── */
export interface AnalyticsLineChartProps {
  data?: AnalyticsDataPoint[]
  gradientStops?: AnalyticsGradientStop[]
  dotColors?: string[]
  gridLines?: number
  height?: number
  pinnedIndices?: number[]
  valueLabel?: string
  formatValue?: (value: number) => string
  formatDate?: (raw: string) => string
  className?: string
}

export function AnalyticsLineChart({
  data = DEFAULT_DATA,
  gradientStops = DEFAULT_GRADIENT,
  dotColors,
  gridLines = 5,
  height = 280,
  pinnedIndices,
  valueLabel = "clicks",
  formatValue,
  formatDate,
  className,
}: AnalyticsLineChartProps) {
  const wrapRef = useRef<HTMLDivElement | null>(null)
  const svgRef = useRef<SVGSVGElement | null>(null)
  const [hovered, setHovered] = useState<number | null>(null)
  const [wrapRect, setWrapRect] = useState({ w: 600, h: 280 })

  const VB_W = 600
  const VB_H = height
  const pad = useMemo(() => ({ t: 48, r: 48, b: 36, l: 48 }), [])
  const iW = VB_W - pad.l - pad.r
  const iH = VB_H - pad.t - pad.b

  useEffect(() => {
    const el = wrapRef.current
    if (!el) {
      return
    }
    const ro = new ResizeObserver((entries) => {
      const r = entries[0].contentRect
      setWrapRect({ w: r.width, h: r.height })
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const points = useMemo(() => {
    const vs = data.map((d) => d.value)
    const mn = Math.min(...vs),
      mx = Math.max(...vs),
      rng = mx - mn || 1
    return data.map((d, i) => ({
      ...d,
      x: pad.l + (i / Math.max(data.length - 1, 1)) * iW,
      y: pad.t + iH - ((d.value - mn) / rng) * iH,
      formattedDate: fmtDate(d.date),
      color: dotColor(i, data.length, dotColors),
    }))
  }, [data, iW, iH, pad, dotColors])

  const pathD = useMemo(
    () =>
      points
        .map((p, i) => `${i ? "L" : "M"}${p.x.toFixed(1)},${p.y.toFixed(1)}`)
        .join(" "),
    [points]
  )

  const pinned = useMemo(() => {
    if (pinnedIndices) {
      return pinnedIndices
    }
    if (points.length >= 3) {
      return [2, points.length - 1]
    }
    return points.length === 2 ? [0, 1] : [0]
  }, [pinnedIndices, points.length])

  const onMove = useCallback(
    (e: React.MouseEvent<SVGSVGElement>) => {
      const svg = svgRef.current
      if (!svg) {
        return
      }
      const r = svg.getBoundingClientRect()
      const mx = ((e.clientX - r.left) / r.width) * VB_W
      let ci = 0,
        md = Number.POSITIVE_INFINITY
      points.forEach((p, i) => {
        const d = Math.abs(p.x - mx)
        if (d < md) {
          md = d
          ci = i
        }
      })
      setHovered(md < 48 ? ci : null)
    },
    [points]
  )

  const active = useMemo(() => {
    const s = new Set(pinned)
    if (hovered !== null) {
      s.add(hovered)
    }
    return s
  }, [pinned, hovered])

  const sx = wrapRect.w / VB_W

  const gradId = `g-${useId().replaceAll(":", "")}`

  return (
    <div
      className={cn(className)}
      data-slot="analytics-line-chart"
      ref={wrapRef}
      style={{
        position: "relative",
        maxWidth: VB_W,
        userSelect: "none",
        WebkitFontSmoothing: "antialiased",
      }}
    >
      <svg
        aria-label="Analytics line chart"
        data-slot="analytics-line-chart-svg"
        onMouseLeave={() => setHovered(null)}
        onMouseMove={onMove}
        ref={svgRef}
        role="img"
        style={{
          width: "100%",
          height: "auto",
          display: "block",
          overflow: "visible",
        }}
        viewBox={`0 0 ${VB_W} ${VB_H}`}
      >
        <defs>
          <linearGradient id={gradId} x1="0%" x2="100%" y1="0%" y2="0%">
            {gradientStops.map((s) => (
              <stop
                key={`${s.offset}-${s.color}`}
                offset={s.offset}
                stopColor={s.color}
              />
            ))}
          </linearGradient>
        </defs>

        {/* Grid */}
        {Array.from({ length: gridLines }).map((_, i) => {
          const y = pad.t + (i / (gridLines - 1)) * iH
          return (
            <line
              key={`grid-${y.toFixed(2)}`}
              stroke="var(--border)"
              strokeWidth="1"
              x1={pad.l}
              x2={pad.l + iW}
              y1={y}
              y2={y}
            />
          )
        })}

        {/* Line — stroke-dashoffset draw */}
        <path
          d={pathD}
          fill="none"
          stroke={`url(#${gradId})`}
          strokeLinecap="round"
          strokeLinejoin="round"
          strokeWidth="2.5"
        />

        {/* Dots — hidden when tooltip is active (connector circle takes over) */}
        {points.map((p, i) => {
          const isActive = active.has(i)
          return (
            <g key={`${p.date}-${p.label}-${p.value}`}>
              {/* Main dot — hidden while the tooltip connector circle is showing */}
              <circle
                cx={p.x}
                cy={p.y}
                fill={p.color}
                r="4"
                stroke="var(--card)"
                strokeWidth="2.5"
                style={{
                  opacity: isActive ? 0 : 1,
                  transition: `opacity ${isActive ? "120ms" : "350ms"} ease`,
                }}
              />
              {/* Hit target */}
              <circle
                cx={p.x}
                cy={p.y}
                fill="transparent"
                r="22"
                style={{ cursor: "pointer" }}
              />
            </g>
          )
        })}
      </svg>

      {/* Tooltip layer */}
      {points.map((p, i) => (
        <AnalyticsTooltip
          color={p.color}
          formatDate={formatDate}
          formatValue={formatValue}
          isHovered={hovered === i}
          key={`tooltip-${p.date}-${p.label}-${p.value}`}
          point={p}
          px={p.x * sx}
          py={p.y * sx}
          show={active.has(i)}
          expand={p.x > VB_W / 2 ? "left" : "right"}
          side={p.y < pad.t + iH * 0.45 ? "bottom" : "top"}
          valueLabel={valueLabel}
        />
      ))}
    </div>
  )
}

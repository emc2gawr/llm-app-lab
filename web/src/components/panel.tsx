/**
 * Frame 的薄封装：把全站统一的密度和间距收在一处。
 *
 * 为什么需要它：`Frame` 有 variant / spacing / stacked / dense 四个维度，
 * 每个页面各写一次必然出现 `spacing="sm"` 和 `spacing="default"` 混用，
 * 表现为相邻面板的内边距差 2px —— 单看不明显，整页看就是"没对齐"。
 *
 * 结构照抄 registry 里 c-frame-1 的真实示例：
 *   Frame > [FrameHeader] + FramePanel + [FrameFooter]
 * 三个骨架节点都是 Frame 的**直接子元素**。把 FrameHeader 塞进 FramePanel
 * 会叠加两层内边距（两层都自带 px/py），视觉上标题会明显往右缩。
 */

import {
  Frame,
  FrameDescription,
  FrameFooter,
  FrameHeader,
  FramePanel,
  FrameTitle,
} from "@/components/reui/frame"
import { cn } from "cn"

type PanelProps = Omit<React.ComponentProps<typeof Frame>, "children"> & {
  /** 面板标题；不传则不渲染标题栏。 */
  title?: React.ReactNode
  /** 标题下的一句话说明。 */
  description?: React.ReactNode
  /** 标题栏右侧的动作区。 */
  actions?: React.ReactNode
  /** 底部区域，通常放元信息或一个次要按钮。 */
  footer?: React.ReactNode
  /** 页脚是否贴边（无 padding）。默认 false。 */
  footerFlush?: boolean
  children?: React.ReactNode
}

/**
 * 带标题栏的单面板。内容自动放进 `FramePanel`。
 */
export function Panel({
  title,
  description,
  actions,
  footer,
  children,
  className,
  spacing = "sm",
  ...props
}: PanelProps) {
  const hasHeader = Boolean(title || description || actions)

  return (
    <Frame spacing={spacing} className={cn("min-w-0", className)} {...props}>
      {hasHeader ? (
        <FrameHeader className="flex-row items-start justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-0.5">
            {title ? <FrameTitle>{title}</FrameTitle> : null}
            {description ? (
              <FrameDescription className="text-xs">{description}</FrameDescription>
            ) : null}
          </div>
          {actions ? (
            <div className="flex shrink-0 flex-wrap items-center gap-2">
              {actions}
            </div>
          ) : null}
        </FrameHeader>
      ) : null}

      <FramePanel>{children}</FramePanel>

      {footer ? <FrameFooter>{footer}</FrameFooter> : null}
    </Frame>
  )
}

/**
 * 多面板的并排布局容器。
 *
 * **它是一层纯 div 网格，本身不是 Frame。** 早期版本把它写成"裸 Frame"，
 * 结果是 Frame 里面套 Frame：外框多一圈 1px 边框、白边多出 6px，
 * 两个本来该左右并排的区域也被 Frame 的 `flex-col` 堆成了上下排列。
 *
 * 为什么不能共用一个 Frame：并排的两块各自都要有标题栏，
 * 而一个 Frame 只有一个 FrameHeader。所以只能是"两个独立 Frame + 一个网格外壳"。
 *
 * 默认单列（390px 下必须不横向滚动），`lg` 起并排。
 */
export function PanelGroup({
  className,
  ...props
}: React.ComponentProps<"div">) {
  return (
    <div
      className={cn("grid gap-4 lg:grid-cols-2", className)}
      {...props}
    />
  )
}

/**
 * 单 Frame 内的多面板纵向堆叠（KPI 一行、或一个面板里分几段）。
 * 这里用 `stacked` 让相邻 FramePanel 的圆角与边框咬合成一张表。
 */
export function FrameStack({
  className,
  ...props
}: React.ComponentProps<typeof Frame>) {
  return (
    <Frame
      spacing="sm"
      stacked
      className={cn("min-w-0", className)}
      {...props}
    />
  )
}

/** 面板内的垂直内容区，统一 gap，避免各页各写一套 space-y。 */
export function PanelBody({
  className,
  ...props
}: React.ComponentProps<"div">) {
  return <div className={cn("flex flex-col gap-3", className)} {...props} />
}

export { FramePanel }

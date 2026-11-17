/**
 * 写操作审批卡（W8-B3）。
 *
 * ## 为什么这张卡不能塞进工具轨迹的折叠区
 *
 * 轨迹默认收起，而审批是**阻塞**的：模型停在那里等答复，用户不点就永远
 * 不会继续，120 秒后自动变成 `unavailable`（等于拒绝）。把唯一能让对话往下走
 * 的按钮放进一个需要点开才看得见的区域，等于让用户去猜为什么没反应。
 *
 * ## 为什么挂在输入框正上方而不是消息流里
 *
 * 消息流会滚动。用户一边读代码一边等，新消息进来就把那条卡片推出屏幕，
 * 而它恰恰是整页唯一需要在 120 秒内被看见的东西。输入框上方是这一页里
 * 位置最稳定的地方 —— 它的位置只由「输入框在哪」决定。
 *
 * ## 为什么把参数原样展示出来
 *
 * 审批的全部价值在于用户能不能判断"这条命令会做什么"。只显示工具名，
 * 用户只能凭名字猜；而 `write_file` 的差别全在路径和内容上 —— 写进
 * `~/project/README.md` 和写进 `~/.ssh/authorized_keys` 是同一句工具名。
 * 后端刻意不在审批帧里复制一份参数（会与 `tool_call` 帧漂移），所以这里
 * 用帧里给的 `preview` 摘要，或者由调用方从轨迹里找出那次调用的原文。
 *
 * ## 外观（2026-11 布局落版）
 *
 * 不再用 shadcn `Alert`：`Alert` 是一个「通知条」，它把图标、标题、正文
 * 全挤在一行左对齐的栅格里，而这张卡要表达的是「一件事 + 一个决定」。
 * 卡面照 demo `chat-thread` 里那张审批卡：
 * `max-w-[26rem] rounded-2xl border border-border/60 bg-background p-3.5
 * dark:bg-popover` —— 左侧 `size-8 rounded-xl` 图标块、标题 `text-[13px]
 * font-medium leading-tight` / 说明 `mt-1 text-[11px]`、参数块
 * `mt-3 rounded-xl bg-foreground/[0.04] px-3 py-2 font-mono text-[11px]`、
 * 右下角一排 `h-7` 药丸按钮（拒绝在前、允许一次在后）。
 *
 * 宽度 `max-w-[26rem]`（416px）刻意比正文列（36rem）窄得多：它是**插入**
 * 在对话里的一张"确认单"，不是一条消息 —— 同宽会让人以为它是回答的一部分。
 *
 * 颜色只剩两种状态（DESIGN.md 规则 5，琥珀色整套退役）：
 * - 删除类操作 = 破坏性 = 淡红底 + 红图标 + 红色主按钮；
 * - 其余写操作 = 中性 = 淡前景底 + muted 图标 + 墨色主按钮。
 *
 * `run_code`（在沙箱里运行代码）归到**破坏性**那一档，和删除同级：它跑的是
 * 模型刚写出来的任意代码，能删目录、能起子进程、能读环境变量；而写/改文件
 * 至少能从参数里看出改了什么。同一个「允许」按钮，两件事的决心不一样。
 *
 * 「2 分钟内不答复会自动取消」这行提示留在按钮行右侧：它是这张卡存在
 * 时限的唯一说明，删掉之后用户会以为它可以一直挂着。
 */

import { useState } from "react"
import {
  ChevronRightIcon,
  CircleAlertIcon,
  LoaderCircleIcon,
  PenLineIcon,
  ShieldAlertIcon,
  ShieldCheckIcon,
  ShieldQuestionIcon,
  TerminalIcon,
  Trash2Icon,
} from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  field,
  ghostButton,
  inkButton,
  mono,
} from "@/components/assistant-ui/elements/surfaces"
import { cn } from "cn"
import type { AgentApprovalRequest } from "@/lib/api"

type ToolDescription = {
  /** 一句人话，用在标题上。 */
  verb: string
  icon: typeof PenLineIcon
  /** 删除类操作按破坏性配色；其余写操作走中性色。 */
  destructive: boolean
}

/**
 * 工具名 → 一句人话 + 图标。
 *
 * 认不出的工具名也照样展示（走 `/x/` 分支），只是没有专门文案：MCP 服务器
 * 可以带来任意名字的写工具，白名单式的判断会让它们全部显示成"未知操作"，
 * 而用户真正需要知道的是"它要写东西"这件事。
 */
function describeTool(name: string): ToolDescription {
  if (name === "write_file") {
    return { verb: "写入文件", icon: PenLineIcon, destructive: false }
  }
  if (name === "edit_file") {
    return { verb: "修改文件", icon: PenLineIcon, destructive: false }
  }
  if (name === "delete_file") {
    return { verb: "删除文件", icon: Trash2Icon, destructive: true }
  }
  if (name === "run_code") {
    // 跑任意代码和「写一个文件」不是一个量级：它能删目录、能读环境变量、
    // 能起子进程。用兜底的「执行写操作」概括它，用户点允许时并不知道自己
    // 在批准什么。所以给它自己的动词，并按破坏性配色。
    return { verb: "在沙箱里运行代码", icon: TerminalIcon, destructive: true }
  }
  return { verb: "执行写操作", icon: ShieldQuestionIcon, destructive: false }
}

export type ApprovalCardProps = {
  request: AgentApprovalRequest
  /** 参数原文（从同 `toolCallId` 的 `tool_call` 帧里取）。空串表示没找到。 */
  argumentsText: string
  /** 正在提交答复。 */
  busy: boolean
  onAnswer: (decision: "allowed-once" | "rejected") => void
}

export function ApprovalCard({
  request,
  argumentsText,
  busy,
  onAnswer,
}: ApprovalCardProps) {
  const [expanded, setExpanded] = useState(false)
  const { verb, icon: Icon, destructive } = describeTool(request.toolName)
  const preview = argumentsText.length > 0 ? argumentsText : request.preview
  const long = preview.length > 320
  const shown = expanded || !long ? preview : `${preview.slice(0, 320)}…`

  return (
    <div
      role="group"
      aria-label={`需要你确认：${verb}`}
      // 卡面照 demo 的审批卡：窄卡（26rem）+ 淡描边 + `p-3.5`。
      // `mb-2`：它和输入框之间要留一指缝，紧贴会让两个描边糊成一条。
      className="mb-2 flex w-full max-w-[26rem] flex-col gap-3 rounded-2xl border border-border/60 bg-background p-3.5 dark:bg-popover"
    >
      <div className="flex items-start gap-2.5">
        <div
          className={cn(
            "flex size-8 shrink-0 items-center justify-center rounded-xl",
            destructive
              ? "bg-red-600/10 text-red-600 dark:bg-red-400/10 dark:text-red-400"
              : "bg-foreground/[0.05] text-muted-foreground dark:bg-foreground/[0.06]"
          )}
        >
          <Icon className="size-4" />
        </div>
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <p className="text-[13px] leading-tight font-medium">需要你确认：{verb}</p>
          <p className="text-muted-foreground text-[11px] leading-relaxed">
            模型想调用{" "}
            <code className={cn(mono, "text-foreground/70")}>
              {request.toolName}
            </code>
            。批准只对这一次生效；拒绝之后它不会重试，也不会换个写法重来。
          </p>
        </div>
      </div>

      {preview.length > 0 ? (
        <div className="flex flex-col gap-1.5">
          {/* 参数块照 demo：`mt-3` 那层的等价物是外层 `gap-3`；
              底色用 `field`（`bg-foreground/[0.04]`）而不是描边卡 ——
              它是"被朗读的原文"，不是另一个容器。 */}
          <pre
            className={cn(
              field,
              "max-h-40 overflow-y-auto rounded-xl px-3 py-2 whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-foreground/70"
            )}
          >
            {shown}
          </pre>
          {long ? (
            <button
              type="button"
              onClick={() => setExpanded((value) => !value)}
              className="text-muted-foreground hover:text-foreground inline-flex w-fit items-center gap-1 text-[11px] transition-colors motion-reduce:transition-none"
            >
              <ChevronRightIcon
                className={cn(
                  "size-3 transition-transform duration-200 motion-reduce:transition-none",
                  expanded && "rotate-90"
                )}
              />
              {expanded ? "收起" : "展开全部参数"}
            </button>
          ) : null}
        </div>
      ) : (
        <p className={cn(field, "rounded-xl px-3 py-2 text-muted-foreground text-[11px]")}>
          （这次调用的参数没有拿到。批准前请确认你要让它做什么。）
        </p>
      )}

      {/* 按钮行照 demo 的顺序：拒绝在左、允许一次在右，都靠右对齐 ——
          主操作落在右下角，那是最容易按到的位置。
          提示文字排在更右边、`h-7` 那一行的基线里：它只是标注，不该
          跟按钮抢一条线。窄屏会换行，靠 `flex-wrap` 兜住。 */}
      <div className="flex flex-wrap items-center justify-end gap-1.5">
        <span className="text-muted-foreground mr-auto text-[11px] tabular-nums">
          2 分钟内不答复会自动取消
        </span>
        <Button
          type="button"
          variant="ghost"
          disabled={busy}
          onClick={() => onAnswer("rejected")}
          className={cn(ghostButton, "h-7 gap-1.5 px-2.5 text-[11px] font-medium")}
        >
          <CircleAlertIcon className="size-3.5" />
          拒绝
        </Button>
        {/* `variant="ghost"` 而不是默认变体：默认变体带 `bg-primary`（深色实心），
            会和下面 `inkButton` 的 `bg-foreground` 争同一个 `background-color`
            属性 —— 谁赢取决于 Tailwind 生成顺序，属于不该依赖的东西。ghost
            变体不设背景色，墨色只由 `inkButton` 提供，destructive 分支只由
            那串红色提供，两条路都只有一个背景声明。 */}
        <Button
          type="button"
          variant="ghost"
          disabled={busy}
          onClick={() => onAnswer("allowed-once")}
          className={cn(
            "h-7 gap-1.5 px-3 text-[11px] font-medium",
            destructive
              ? "bg-red-600 text-white hover:bg-red-600/90 dark:bg-red-500 dark:hover:bg-red-500/90"
              : inkButton
          )}
        >
          {busy ? (
            <LoaderCircleIcon className="size-3.5 animate-spin motion-reduce:animate-none" />
          ) : (
            <ShieldCheckIcon className="size-3.5" />
          )}
          允许一次
        </Button>
      </div>
    </div>
  )
}

/**
 * 已结束的审批留下的说明行（允许/拒绝/超时之后）。
 *
 * 和 `ApprovalCard` 分开：卡片是"要你做决定"，这里是"做完了，记一笔"。
 * 用同一个组件加 `disabled` 会让用户以为还能再点一次。
 */
export function ApprovalResultNote({
  outcome,
  toolName,
}: {
  outcome: "allowed-once" | "rejected" | "cancelled" | "unavailable"
  toolName: string
}) {
  const text =
    outcome === "allowed-once"
      ? `已允许 ${toolName} 执行`
      : outcome === "rejected"
        ? `你拒绝了 ${toolName}，文件没有改动`
        : outcome === "cancelled"
          ? `${toolName} 的审批被取消（会话中断或页面关闭）`
          : `${toolName} 的审批超时，没有执行`
  // 只有服务端产生的两种结局用红色强调：它们是"你什么都没做，但操作也没发生"，
  // 最容易让人以为工具坏了。用户自己点的那两种用中性色，因为用户知道发生了什么。
  // （原来这两种是琥珀色；DESIGN.md 规则 5 把琥珀色整套退役，改成淡红 ——
  // 它们确实属于"异常"那一档。）
  const tone =
    outcome === "cancelled" || outcome === "unavailable"
      ? "text-red-600 dark:text-red-400"
      : "text-muted-foreground"

  return (
    <p className={cn("mb-2 flex items-center gap-1.5 text-xs", tone)}>
      <ShieldAlertIcon className="size-3.5 shrink-0" />
      {text}
    </p>
  )
}

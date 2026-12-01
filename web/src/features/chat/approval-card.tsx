/**
 * 写操作审批卡：阻塞对话，120 秒不答复自动变成 `unavailable`（等于拒绝）。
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
  verb: string
  icon: typeof PenLineIcon
  destructive: boolean
}

/**
 * 工具名 → 一句人话 + 图标；认不出的也照样展示（MCP 写工具可能是任意名字）。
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
    // 跑任意代码和写文件不是一个量级（能删目录、读环境变量、起子进程），单独给动词并按破坏性配色。
    return { verb: "在沙箱里运行代码", icon: TerminalIcon, destructive: true }
  }
  return { verb: "执行写操作", icon: ShieldQuestionIcon, destructive: false }
}

export type ApprovalCardProps = {
  request: AgentApprovalRequest
  /** 参数原文（从同 `toolCallId` 的 `tool_call` 帧里取）。空串表示没找到。 */
  argumentsText: string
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
      className="mb-2 flex w-full flex-col gap-3 rounded-2xl border border-border/60 bg-background p-3.5 dark:bg-popover"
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
            。批准只对这一次生效。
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
 * 审批结束后的说明行；与 `ApprovalCard` 分开，避免用户以为还能再点一次。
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
  // 服务端产生的两种结局（取消 / 超时）用红色：用户什么都没做，操作也没发生。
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

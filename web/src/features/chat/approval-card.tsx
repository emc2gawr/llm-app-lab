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
 */

import { useState } from "react"
import {
  CircleAlertIcon,
  LoaderCircleIcon,
  PenLineIcon,
  ShieldAlertIcon,
  ShieldCheckIcon,
  ShieldQuestionIcon,
  Trash2Icon,
} from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { cn } from "cn"
import type { AgentApprovalRequest } from "@/lib/api"

type ToolDescription = {
  /** 一句人话，用在标题上。 */
  verb: string
  icon: typeof PenLineIcon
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
    return { verb: "写入文件", icon: PenLineIcon }
  }
  if (name === "edit_file") {
    return { verb: "修改文件", icon: PenLineIcon }
  }
  if (name === "delete_file") {
    return { verb: "删除文件", icon: Trash2Icon }
  }
  return { verb: "执行写操作", icon: ShieldQuestionIcon }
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
  const { verb, icon: Icon } = describeTool(request.toolName)
  const preview = argumentsText.length > 0 ? argumentsText : request.preview
  const long = preview.length > 320
  const shown = expanded || !long ? preview : `${preview.slice(0, 320)}…`

  return (
    <Alert
      className={cn(
        "mb-2 border-amber-500/40 bg-amber-500/5",
        "[&>svg]:text-amber-600 dark:[&>svg]:text-amber-500"
      )}
    >
      <Icon />
      <AlertTitle>需要你确认：{verb}</AlertTitle>
      <AlertDescription>
        <p className="text-muted-foreground text-xs">
          模型想调用{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-[11px]">
            {request.toolName}
          </code>
          。批准只对这一次生效；拒绝之后它不会重试，也不会换个写法重来。
        </p>

        {preview.length > 0 ? (
          <div className="mt-2">
            <pre className="max-h-40 overflow-y-auto whitespace-pre-wrap break-words rounded-md bg-muted/60 px-2 py-1.5 font-mono text-[11px]">
              {shown}
            </pre>
            {long ? (
              <button
                type="button"
                className="mt-1 text-[11px] text-muted-foreground underline underline-offset-2 hover:text-foreground"
                onClick={() => setExpanded((value) => !value)}
              >
                {expanded ? "收起" : "展开全部参数"}
              </button>
            ) : null}
          </div>
        ) : (
          <p className="mt-1 text-muted-foreground text-xs">
            （这次调用的参数没有拿到。批准前请确认你要让它做什么。）
          </p>
        )}

        <div className="mt-2.5 flex items-center gap-1.5">
          <Button
            type="button"
            size="sm"
            disabled={busy}
            onClick={() => onAnswer("allowed-once")}
          >
            {busy ? (
              <LoaderCircleIcon className="animate-spin" />
            ) : (
              <ShieldCheckIcon />
            )}
            允许一次
          </Button>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={busy}
            onClick={() => onAnswer("rejected")}
          >
            <CircleAlertIcon />
            拒绝
          </Button>
          <span className="ml-auto text-[11px] text-muted-foreground">
            2 分钟内不答复会自动取消
          </span>
        </div>
      </AlertDescription>
    </Alert>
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
  // 只有服务端产生的两种结局用琥珀色强调：它们是"你什么都没做，但操作也没发生"，
  // 最容易让人以为工具坏了。用户自己点的那两种用中性色，因为用户知道发生了什么。
  const tone =
    outcome === "cancelled" || outcome === "unavailable"
      ? "text-amber-600 dark:text-amber-500"
      : "text-muted-foreground"

  return (
    <p className={cn("mb-2 flex items-center gap-1.5 text-xs", tone)}>
      <ShieldAlertIcon className="size-3.5" />
      {text}
    </p>
  )
}

/**
 * 常驻待办面板（B2）。
 *
 * 挂在输入框正上方（`chat-page.tsx` 的 composer 里，审批卡之下、模式开关之上）。
 * 待办是「这一轮还剩什么没做」，而「我要不要再说一句」这个念头恰好发生在看着
 * 输入框的时刻 —— 两者挨着才有用。放进消息流里，滚下去就看不见了。
 *
 * ## 三个决定
 *
 * 1. **条目没有 id**。后端 `todo.py` 是整份替换（last-write-wins），条目不需要
 *    稳定身份；`key` 用 `content`，后端也已经保证同一份清单里 content 不重复。
 * 2. **展开与否跟着数据走**：还有 `in_progress` 就展开，全做完就收起。恒定展开
 *    会让"已经跑完的任务"永远占着输入框上方一百多像素；恒定收起则看不见它
 *    正在做什么。用户手动点过之后以用户为准（`override`）。
 * 3. **进度文字省掉零**：`3 项已完成 · 1 项进行中`，计数为零的那段直接不说 ——
 *    面板本来就窄，`0 项待办` 只占位置。
 */

import { useState } from "react"
import { CheckIcon, ChevronRightIcon, ListChecksIcon } from "lucide-react"

import { cn } from "cn"
import { paper } from "@/components/assistant-ui/elements/surfaces"
import type { AgentTodoItem, AgentTodoStatus } from "@/lib/api"

const PROGRESS_LABEL: Record<AgentTodoStatus, string> = {
  completed: "项已完成",
  in_progress: "项进行中",
  pending: "项待办",
}

/** 摘要行的顺序：做完的、在做的、还没开始的。人关心的是进度，不是原始顺序。 */
const PROGRESS_ORDER: readonly AgentTodoStatus[] = [
  "completed",
  "in_progress",
  "pending",
]

function progressText(todos: AgentTodoItem[]): string {
  const parts: string[] = []
  for (const status of PROGRESS_ORDER) {
    const count = todos.filter((item) => item.status === status).length
    if (count > 0) {
      parts.push(`${count} ${PROGRESS_LABEL[status]}`)
    }
  }
  return parts.join(" · ")
}

/**
 * 一项的状态标记。
 *
 * 颜色只用来标状态（DESIGN.md 规则 5）：做完 = 绿勾，在做 = 蓝点（和「正在
 * 流式」同一个蓝），没开始 = 一个空心圈。空心圈而不是灰点：灰点和「禁用」长得
 * 一样，而待办不是禁用，是「还没轮到」。
 *
 * 单独导出是因为工具轨迹那一行也要用它（`tool-steps.tsx` 里 `todo_write`
 * 的展开区直接复用，免得两处各画一套状态点）。
 */
export function TodoStatusMark({
  status,
  className,
}: {
  status: AgentTodoStatus
  className?: string
}) {
  if (status === "completed") {
    return (
      <CheckIcon className={cn("size-3.5 shrink-0 text-emerald-500", className)} />
    )
  }
  if (status === "in_progress") {
    return (
      <span
        aria-hidden
        className={cn(
          "size-1.5 shrink-0 rounded-full bg-blue-500 dark:bg-blue-400",
          className
        )}
      />
    )
  }
  return (
    <span
      aria-hidden
      className={cn(
        "size-1.5 shrink-0 rounded-full border border-foreground/25",
        className
      )}
    />
  )
}

/**
 * 待办面板。
 *
 * `todos` 为空时返回 `null` 而不是渲染一个空盒子：面板只在真有清单时存在，
 * 「待办 0 项」这一行对一个还在对话的页面没有任何信息量。
 */
export function TodoPanel({ todos }: { todos: AgentTodoItem[] }) {
  // `null` = 跟随数据（还有在做的项就展开）；用户点过之后以他为准。
  const [override, setOverride] = useState<boolean | null>(null)
  const running = todos.some((item) => item.status === "in_progress")
  const open = override ?? running

  if (todos.length === 0) {
    return null
  }

  return (
    <section
      aria-label="待办清单"
      // 宽度和审批卡一致（26rem）：两者都是"插在对话里的东西"，不是消息正文。
      className={cn(
        paper,
        "mb-2 flex w-full max-w-[26rem] flex-col overflow-hidden rounded-2xl"
      )}
    >
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOverride(!open)}
        className="hover:bg-foreground/[0.03] flex items-center gap-2 px-3.5 py-2 text-start transition-colors motion-reduce:transition-none"
      >
        <ListChecksIcon className="text-muted-foreground size-3.5 shrink-0" />
        <span className="shrink-0 text-[13px]">待办</span>
        <span className="text-muted-foreground min-w-0 flex-1 truncate text-[11px] tabular-nums">
          {progressText(todos)}
        </span>
        <ChevronRightIcon
          className={cn(
            "text-muted-foreground size-3.5 shrink-0 transition-transform duration-200 motion-reduce:transition-none",
            open && "rotate-90"
          )}
        />
      </button>
      {open ? (
        <ul className="border-border/60 flex max-h-44 flex-col gap-1.5 overflow-y-auto border-t px-3.5 py-2">
          {todos.map((item) => (
            <li
              key={item.content}
              className="flex min-w-0 items-center gap-2 text-[12px]"
            >
              <TodoStatusMark status={item.status} />
              <span
                className={cn(
                  "min-w-0 truncate",
                  item.status === "completed"
                    ? "text-muted-foreground"
                    : "text-foreground/80"
                )}
              >
                {item.content}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  )
}

/**
 * 常驻待办面板：挂在输入框正上方，只在这一轮真有待办时存在。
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
 * 一项的状态标记；`tool-steps.tsx` 的 `todo_write` 展开区也复用它。
 * 空心圈而不是灰点：灰点与「禁用」同观感，而待办是「还没轮到」。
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
 * 待办面板：`todos` 为空时返回 `null` 而不是渲染空盒子。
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
        "mb-2 flex w-full flex-col overflow-hidden rounded-2xl"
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
          // 条目没有 id：后端整份替换（last-write-wins），同份清单里 content 不重复，故用 content 作 key。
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

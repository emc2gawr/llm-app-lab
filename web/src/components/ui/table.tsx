"use client"

import * as React from "react"
import { cn } from "cn"

/**
 * 表格。
 *
 * UPSTREAM NOTE（本项目重写过样式，逻辑未变）：
 * - 行悬停 `hover:bg-muted/50` 改成 `hover:bg-foreground/[0.03]`。`--muted`
 *   在这套设计里只给文字用；用它做整行填充时，悬停行会比它旁边的 `Panel`
 *   背景更亮，看起来像是"这一行被选中了"而不是"鼠标在这里"。
 * - 行线 `border-b` 加 `/60` 透明度，与容器描边同深 —— 表格内部的格线
 *   不该比表格自己的外轮廓更重。
 * - `TableHeader` 改成 `border-b border-border/60`，并且表头文字降一档：
 *   它是标签不是内容。
 * - 单元格内边距从 `p-2` 提到 `px-2.5 py-2`，中文在 `p-2`（8px）下贴着格线。
 * - `TableFooter` 的 `bg-muted/50` 改成 `bg-foreground/[0.02]`。
 */

function Table({ className, ...props }: React.ComponentProps<"table">) {
  return (
    <div
      data-slot="table-container"
      className="relative w-full overflow-x-auto"
    >
      <table
        data-slot="table"
        className={cn("w-full caption-bottom text-[13px]", className)}
        {...props}
      />
    </div>
  )
}

function TableHeader({ className, ...props }: React.ComponentProps<"thead">) {
  return (
    <thead
      data-slot="table-header"
      className={cn("[&_tr]:border-b [&_tr]:border-border/60", className)}
      {...props}
    />
  )
}

function TableBody({ className, ...props }: React.ComponentProps<"tbody">) {
  return (
    <tbody
      data-slot="table-body"
      className={cn("[&_tr:last-child]:border-0", className)}
      {...props}
    />
  )
}

function TableFooter({ className, ...props }: React.ComponentProps<"tfoot">) {
  return (
    <tfoot
      data-slot="table-footer"
      className={cn(
        "border-t border-border/60 bg-foreground/[0.02] font-medium [&>tr]:last:border-b-0",
        className
      )}
      {...props}
    />
  )
}

function TableRow({ className, ...props }: React.ComponentProps<"tr">) {
  return (
    <tr
      data-slot="table-row"
      className={cn(
        "border-b border-border/60 transition-colors hover:bg-foreground/[0.03] has-aria-expanded:bg-foreground/[0.04] data-[state=selected]:bg-foreground/[0.05]",
        className
      )}
      {...props}
    />
  )
}

function TableHead({ className, ...props }: React.ComponentProps<"th">) {
  return (
    <th
      data-slot="table-head"
      className={cn(
        "h-9 px-2.5 text-left align-middle font-medium whitespace-nowrap text-muted-foreground text-[11px] [&:has([role=checkbox])]:pr-0",
        className
      )}
      {...props}
    />
  )
}

function TableCell({ className, ...props }: React.ComponentProps<"td">) {
  return (
    <td
      data-slot="table-cell"
      className={cn(
        "px-2.5 py-2 align-middle whitespace-nowrap [&:has([role=checkbox])]:pr-0",
        className
      )}
      {...props}
    />
  )
}

function TableCaption({
  className,
  ...props
}: React.ComponentProps<"caption">) {
  return (
    <caption
      data-slot="table-caption"
      className={cn("mt-4 text-muted-foreground text-xs", className)}
      {...props}
    />
  )
}

export {
  Table,
  TableHeader,
  TableBody,
  TableFooter,
  TableHead,
  TableRow,
  TableCell,
  TableCaption,
}

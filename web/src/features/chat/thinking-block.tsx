/**
 * 思考过程折叠块：思考中自动展开，正文到达自动收起，用户表态后不再跟随。
 */

import { useEffect, useRef, useState } from "react"

import { ChevronRightIcon } from "lucide-react"

import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import { cn } from "@/lib/utils"

export function ThinkingBlock({ text, streaming }: { text: string; streaming: boolean }) {
  const [userOpen, setUserOpen] = useState<boolean | null>(null)
  // userOpen=null 表示未表态、跟随 streaming；用派生值而非 effect setState（react-hooks/set-state-in-effect）。
  const open = userOpen ?? streaming
  const bodyRef = useRef<HTMLDivElement | null>(null)

  // 思考中持续滚到底：高度固定（max-h-64），不滚只能看到开头。
  useEffect(() => {
    if (!open || !streaming) {
      return
    }
    const node = bodyRef.current
    if (node) {
      node.scrollTop = node.scrollHeight
    }
  }, [open, streaming, text])

  return (
    <Collapsible open={open} onOpenChange={(next) => setUserOpen(next)} className="min-w-0">
      <CollapsibleTrigger className="text-muted-foreground hover:text-foreground flex items-center gap-1 text-[12.5px] transition-colors duration-150">
        <ChevronRightIcon
          className={cn(
            "size-3.5 shrink-0 transition-transform duration-200",
            open && "rotate-90"
          )}
        />
        {streaming ? "正在思考" : "思考过程"}
      </CollapsibleTrigger>
      <CollapsibleContent className="min-w-0">
        <div
          ref={bodyRef}
          className="text-muted-foreground/80 border-border/60 mt-1.5 max-h-64 overflow-y-auto border-l-2 pl-3 text-[12.5px] leading-relaxed whitespace-pre-wrap"
        >
          {text}
        </div>
      </CollapsibleContent>
    </Collapsible>
  )
}

/**
 * 一条回答的「思考过程」折叠块。
 *
 * 推理模型（DeepSeek 的 flash / pro 这类）会先吐几十上百片思考再给正文。
 * 不显示它，界面前 1–2 秒就是空的；显示它又太吵，所以做成折叠：
 * 思考中自动展开（让用户看到"它在动"），正文一到自动收起，之后想看得点一下。
 *
 * `userOpen` 是「用户亲自表态过」的开关：`null` 表示还没表态，此时跟随
 * `streaming` —— 用派生值而不是 effect 里 setState，一来避免
 * `react-hooks/set-state-in-effect`，二来不需要在正文到达时额外渲染一次。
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
  const open = userOpen ?? streaming
  const bodyRef = useRef<HTMLDivElement | null>(null)

  // 思考过程中持续滚到底：这一块的高度是固定的（`max-h-64`），
  // 不滚的话用户看到的永远是开头那几句。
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

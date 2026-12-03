/**
 * 网页搜索结果折叠块：搜索中自动展开，结果到达自动收起，用户点过之后不再跟随。
 */

import { useEffect, useRef, useState } from "react"

import { ChevronRightIcon, GlobeIcon } from "lucide-react"

import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import type { WebSearchReport } from "@/lib/api"
import { cn } from "@/lib/utils"

/** 从 URL 里取域名给结果加来源标签；裸地址（IP/本地）原样返回。 */
function hostOf(url: string): string {
  try {
    return new URL(url).host
  } catch {
    return url
  }
}

function summaryOf(report: WebSearchReport | undefined, busy: boolean): string {
  if (busy) {
    return "正在搜索网页…"
  }
  if (!report) {
    return "网页搜索"
  }
  const fetch = report.action === "fetch"
  if (report.error) {
    return fetch ? "读取网页出错" : "搜索出错"
  }
  if (report.results.length === 0) {
    return fetch ? "没有读到网页正文" : "搜索未返回结果"
  }
  const secs = `${(report.elapsedMs / 1000).toFixed(1)}s`
  if (fetch) {
    const size = report.chars > 0 ? ` · ${report.chars} 字` : ""
    const cut = report.truncated ? "（已截断）" : ""
    return `已读取 ${hostOf(report.results[0].url)} · ${secs}${size}${cut}`
  }
  return `已搜索 ${report.results.length} 条 · ${secs}`
}

export function WebSearchBlock({
  report,
  busy,
}: {
  report?: WebSearchReport
  busy: boolean
}) {
  const [userOpen, setUserOpen] = useState<boolean | null>(null)
  // 未表态时：搜索中展开，拿到结果后收起（结果多，展开会把回答推下去很远）。
  const following = busy || (report !== undefined && !report.error && report.results.length === 0)
  const open = userOpen ?? following
  const bodyRef = useRef<HTMLDivElement | null>(null)

  // 搜索中滚到底：结果一条条到达时保持最后一条可见。
  useEffect(() => {
    if (!open || !busy) {
      return
    }
    const node = bodyRef.current
    if (node) {
      node.scrollTop = node.scrollHeight
    }
  }, [open, busy, report])

  const hasBody =
    busy || report !== undefined
  if (!hasBody) {
    return null
  }

  return (
    <Collapsible open={open} onOpenChange={(next) => setUserOpen(next)} className="min-w-0">
      <CollapsibleTrigger className="text-muted-foreground hover:text-foreground flex items-center gap-1 text-[12.5px] transition-colors duration-150">
        <ChevronRightIcon
          className={cn(
            "size-3.5 shrink-0 transition-transform duration-200",
            open && "rotate-90"
          )}
        />
        <GlobeIcon className="size-3.5 shrink-0" />
        {summaryOf(report, busy)}
      </CollapsibleTrigger>
      <CollapsibleContent className="min-w-0">
        <div
          ref={bodyRef}
          className="border-border/60 mt-1.5 max-h-64 overflow-y-auto border-l-2 pl-3"
        >
          {report?.error ? (
            <p className="text-muted-foreground/80 text-[12.5px] leading-relaxed">
              联网失败：{report.error}
            </p>
          ) : null}
          {report && report.results.length > 0 ? (
            <ol className="flex flex-col gap-2">
              {report.results.map((hit, index) => (
                <li key={hit.url} className="min-w-0 text-[12.5px] leading-relaxed">
                  <a
                    href={hit.url}
                    target="_blank"
                    rel="noreferrer"
                    className="text-foreground/85 hover:text-foreground break-words underline-offset-2 hover:underline"
                  >
                    {index + 1}. {hit.title || hit.url}
                  </a>
                  <span className="text-muted-foreground/60 ml-1.5">{hostOf(hit.url)}</span>
                  {hit.snippet ? (
                    <p className="text-muted-foreground/70 mt-0.5 line-clamp-2">{hit.snippet}</p>
                  ) : null}
                </li>
              ))}
            </ol>
          ) : busy ? (
            <p className="text-muted-foreground/70 text-[12.5px]">正在检索搜索引擎…</p>
          ) : report ? (
            <p className="text-muted-foreground/70 text-[12.5px]">没有返回结果。</p>
          ) : null}
        </div>
      </CollapsibleContent>
    </Collapsible>
  )
}

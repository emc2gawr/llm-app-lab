/** 「索引用的是谁」信息条（只读）：`chunks.embedding` 存的是入库时的向量，请求时换模型会让排序变成噪声；`RERANK_ENABLED=false` 时不显示精排项，而不是显示「已关闭」。 */

import { cn } from "cn"

import { mono } from "@/components/assistant-ui/elements/surfaces"
import type { IndexInfoState } from "@/features/rag/use-index-info"

const noteRow = "flex flex-wrap items-center gap-x-2 gap-y-1 text-muted-foreground"

export function IndexInfoBar({
  state,
  className,
}: {
  state: IndexInfoState
  className?: string
}) {
  if (state.phase === "loading") {
    return (
      <p className={cn("text-[11px] text-muted-foreground", className)}>
        正在读取索引配置…
      </p>
    )
  }

  // 拿不到就不显示：这是一条说明性信息，不该挡住检索 / 问答本身。
  if (state.phase === "error") {
    return null
  }

  const info = state.data

  return (
    <div className={cn(noteRow, className)}>
      <span className={cn(mono, "flex min-w-0 items-baseline gap-1")}>
        <span className="shrink-0 text-muted-foreground/70">索引</span>
        <span className="min-w-0 truncate text-foreground/70">
          {info.embedding_model}
        </span>
        <span className="shrink-0 tabular-nums">
          · {info.embedding_provider} · {info.dim} 维
        </span>
      </span>

      {info.rerank_enabled && info.rerank_model ? (
        <span className={cn(mono, "flex min-w-0 items-baseline gap-1")}>
          <span className="shrink-0 text-muted-foreground/70">精排</span>
          <span className="min-w-0 truncate text-foreground/70">
            {info.rerank_model}
          </span>
          {info.rerank_provider ? (
            <span className="shrink-0">· {info.rerank_provider}</span>
          ) : null}
        </span>
      ) : null}

      {/* 只留「换索引模型要重建」这一条约束：机制放在 title 里，
          需要的人 hover 就看到。字号必须和上面两组系统信息一样落在
          11px 档，否则这条脚注里最后一句会比前面都大，读起来像突然
          换了个人说话。 */}
      <span
        className={cn(
          mono,
          "cursor-help underline decoration-border underline-offset-2 transition-colors duration-200 hover:text-foreground/80 motion-reduce:transition-none"
        )}
        title="chunks.embedding 存的是入库时那个模型的向量。请求时换模型，query 与库里的向量就不在同一个空间了 —— 余弦距离照样给数、照样 200，但排序是噪声。"
      >
        换索引模型要重建全部向量
      </span>
    </div>
  )
}

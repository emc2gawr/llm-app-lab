/**
 * 「索引用的是谁」信息条 —— 只读。
 *
 * 这个组件存在的理由不是展示，是**解释为什么这里没有下拉框**：
 * 用户看到问答页能换模型、检索页不能，第一反应是「这里漏了」。真实原因是
 * `chunks.embedding` 里存的是入库时那个模型的向量，请求时换模型会让 query
 * 与库里的向量不在同一个空间 —— 余弦距离照样给数、照样 200，但排序是噪声。
 *
 * `RERANK_ENABLED=false` 时不显示精排那一项，而不是显示「已关闭」：
 * 关掉的配置不该在信息条里占一个位置。
 *
 * ## 2026-11-15：降级成一行等宽注脚
 *
 * 原来它是「索引 + 模型 + 括号 + 精排 + 一整句解释」的 flex-wrap 段落，
 * 视觉上跟正文一个量级，抢标题的注意力。现在整行 `font-mono` 11px：
 * 等宽字天然读起来像「系统信息」而不是「要你读的一段话」，11px 让它
 * 明确落在页脚注的位置。分隔符从空格换成 `·`，与检索结果元信息同一套语法
 * （`deepseek-embed · 1024 维`）。
 */

import { cn } from "cn"

import { mono } from "@/components/assistant-ui/elements/surfaces"
import type { IndexInfoState } from "@/features/rag/use-index-info"

/** 页脚注的统一配方：等宽、11px、低对比度、不换行挤压。 */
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

      {/* 这句是整条信息的重点，但要能用一句话读完：不解释机制，只解释
          「为什么不能换」。机制放在 title 里，需要的人 hover 就看到。
          字号必须跟上面两段一样落在 11px 档：它原来是 13px 正文，
          于是这条「脚注」里最后一句比前面两组系统信息都大，读起来像
          突然换了个人说话，而且 13px 撑不住 52rem 宽度会折成第二行。 */}
      <span
        className={cn(
          mono,
          "cursor-help underline decoration-border underline-offset-2 transition-colors duration-200 hover:text-foreground/80 motion-reduce:transition-none"
        )}
        title="chunks.embedding 存的是入库时那个模型的向量。请求时换模型，query 与库里的向量就不在同一个空间了 —— 余弦距离照样给数、照样 200，但排序是噪声。换索引模型必须重建全部向量。"
      >
        索引模型只在入库时决定，换它要重建全部向量
      </span>
    </div>
  )
}

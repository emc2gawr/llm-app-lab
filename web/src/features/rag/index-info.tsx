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
 */

import type { IndexInfoState } from "@/features/rag/use-index-info"

export function IndexInfoBar({
  state,
  className,
}: {
  state: IndexInfoState
  className?: string
}) {
  if (state.phase === "loading") {
    return (
      <p className={className ?? "text-muted-foreground text-xs"}>正在读取索引配置…</p>
    )
  }

  // 拿不到就不显示：这是一条说明性信息，不该挡住检索 / 问答本身。
  if (state.phase === "error") {
    return null
  }

  const info = state.data

  return (
    <div
      className={
        className ??
        "flex flex-wrap items-center gap-x-3 gap-y-1 text-muted-foreground text-xs"
      }
    >
      <span className="flex items-baseline gap-1">
        <span>索引</span>
        <span className="font-mono">{info.embedding_model}</span>
        <span className="tabular-nums">（{info.embedding_provider}，{info.dim} 维）</span>
      </span>
      {info.rerank_enabled && info.rerank_model ? (
        <span className="flex items-baseline gap-1">
          <span>精排</span>
          <span className="font-mono">{info.rerank_model}</span>
          {info.rerank_provider ? (
            <span className="tabular-nums">（{info.rerank_provider}）</span>
          ) : null}
        </span>
      ) : null}
      <span
        className="cursor-help underline decoration-dotted underline-offset-2"
        title="chunks.embedding 存的是入库时那个模型的向量。请求时换模型，query 与库里的向量就不在同一个空间了 —— 余弦距离照样给数、照样 200，但排序是噪声。换索引模型必须重建全部向量。"
      >
        索引模型只在入库时决定，换它要重建全部向量
      </span>
    </div>
  )
}

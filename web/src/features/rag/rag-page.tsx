/**
 * 检索页：检索。
 *
 * 2026-11-09 调整：原先「上传 → 检索 → 问答」三块同页（交接文档 §8.5 的
 * 因果链叙事），按用户要求拆成两个 tab —— 检索页和问答页。
 * 拆开之后三条联系靠 `RagWorkspaceProvider` 维持：
 * - 参数栏（返回条数 / 模式 / 精排）两边是同一份值，不会出现「检索 k=10、
 *   问答 k=5」这种解释不清的差异；
 * - 命中列表活在这一页，切到问答再切回来还在；
 * - 问答页的「同页上下文」会切回这一页、填好检索词并重查。
 *
 * 2026-11-12 再调整：上传整块搬到「知识库」页。原先这里是「上传 + 检索」，
 * 理由是"先有语料才能检索，它是检索的前置条件"。搬走之后这个理由没有消失，
 * 但被更省地方的方式满足：这一页顶部留一个「管理知识库文档」的入口，
 * 前置条件一句话说清 + 一个跳转，比把上传面板一直摊在这儿更好 ——
 * 检索结果才是这一页的主体，不该每次都先滚过一块上传区。
 *
 * 2026-11-15 第三次调整：52rem 窄列 + 页首行内联 + 去掉外层 Panel。
 * 窄的理由是这一页从上到下只有一条主轴（输入 → 命中 1..5），宽屏下拉通栏
 * 会让条目变成横跨半个屏幕的长条，相似度条飘到视线之外 —— 而那张条正是
 * 用来比较的。窄列把"摘要—元信息—相似度"锁进一屏之内。
 *
 * 这里**刻意不显示"库里 N 份文档"**：检索页是保活的（`App.tsx` 的
 * `KEEP_ALIVE`），挂载一次之后不会再拉数据，去知识库删了几份回来，
 * 这里的数字还是旧的。一个会悄悄说谎的数字，不如不显示 ——
 * 真正需要准确数字的地方是知识库页自己那一行说明。
 */

import { DatabaseIcon } from "lucide-react"
import { cn } from "cn"

import { ghostButton } from "@/components/assistant-ui/elements/surfaces"
import { PageHeader } from "@/components/page-header"
import { IndexInfoBar } from "@/features/rag/index-info"
import { SearchSection } from "@/features/rag/search-section"
import { useIndexInfo } from "@/features/rag/use-index-info"
import { useRagWorkspace } from "@/features/rag/rag-workspace-context"

export function RagPage() {
  const { params, setParams, query, setQuery, search, openKnowledge } =
    useRagWorkspace()
  // 这一页没有「换索引模型」的开关，只有一条说明。信息条就是那个说明的
  // 落点：用户看到问答页能选模型、这里不能，第一反应是「漏了」。
  const indexInfo = useIndexInfo()

  return (
    <div className="mx-auto flex w-full max-w-[52rem] flex-col px-6 pb-16 pt-4">
      {/* 标题与索引说明绑成一组：说明行是标题的注解，不是独立的一块。 */}
      <PageHeader
        title="检索"
        description="只跑召回与精排，不生成回答。用来调参和核对命中。"
        className="[&_h1]:text-[19px]"
        actions={
          // 页头右侧的次级入口：用 `ghostButton` 的 hover/按压手感，
          // 但它是「跳到另一页」而不是图标按钮，所以补上字号与横向内边距。
          <button
            type="button"
            onClick={openKnowledge}
            className={cn(ghostButton, "h-7 gap-1.5 px-2.5 text-[11px]")}
          >
            <DatabaseIcon className="size-3.5" />
            管理知识库文档
          </button>
        }
      />
      <div className="mt-2">
        <IndexInfoBar state={indexInfo.state} />
      </div>

      {/* `rag-search-section` 这个 id 必须保留：问答页的「同页上下文」
          靠它 `scrollIntoView`（见 `rag-workspace-provider.tsx`）。 */}
      <div id="rag-search-section" className="mt-5 flex flex-col">
        <SearchSection
          params={params}
          onParamsChange={setParams}
          search={search}
          query={query}
          onQueryChange={setQuery}
        />
      </div>
    </div>
  )
}

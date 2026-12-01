/**
 * App 布局骨架：侧栏 + 顶栏 + 单列内容区 + 窄屏底部导航。
 *
 * 没有 react-router：页面用 `useState<TabId>` 切换。理由（交接文档 §7.1）：
 * 省掉 SPA fallback 配置、页面之间共享同一份会话状态（尤其 RAG 的 session_id）、
 * 依赖越少越好（这个仓的 CI 不跑前端测试）。
 *
 * **切 tab 不丢东西**：对话 / 检索 / 问答三页首次访问时挂载，之后一直留在
 * 树上，非当前的用 `hidden` 类隐藏（`display:none`）。早先的写法是"只渲染
 * 当前页"，切一次就卸载一次，于是对话消息、命中列表、答案、输入框内容、
 * 滚动位置全没了 —— 用户切过去看一眼再回来，等于从零开始。
 *
 * 为什么不用 `hidden` 属性而是 `hidden` 类：这个 div 带着 `flex` 工具类，
 * `.flex{display:flex}` 的优先级压过 UA 样式表里的 `[hidden]{display:none}`，
 * 结果"隐藏"根本不生效。所以两个状态用互斥的类切换。
 *
 * 为什么是"访问过才挂载"而不是"一开始全挂载"：避免没人看的页面也去发请求。
 * 运行状态页更特殊 —— 它不保活（见 `KEEP_ALIVE`），每次打开都是新数据。
 *
 * ## 布局（2026-11 重做）
 *
 * 内容区不再是"通铺满宽 + p-3/p-4"，而是**每页自己决定列宽并居中**
 * （对话 480–1440px 可拖，见 `features/chat/use-chat-column-width.ts`、
 * 知识库/检索 `max-w-[52rem]`）。所以这一层只负责给出剩余高度和滚动容器，内边距给到
 * 各页自己的 `px-6` —— 如果这里再加一层 padding，页面的 `mx-auto` 就会
 * 相对一个已经缩进过的盒子居中，两侧留白和设计稿对不上。
 *
 * 窄屏底部的 `MobileTabBar` 是这一层的**最后一个 flex 子项**而不是 fixed
 * 浮层：它自己占 56px，内容区自动缩到它上面，所有页面都不需要知道它存在
 * （也就不可能出现"某个页面忘了补底部安全距离"）。
 *
 * 两个 Provider 挂的位置不同，因为它们的作用范围不同：
 * - `RagWorkspaceProvider` 在内容区**内部**：检索与问答是两个 tab，参数、
 *   检索词、命中结果、问答实例必须活在两页之上，否则点「同页上下文」跳过去
 *   就查不到东西、切回来答案也没了。它只服务这两个页面，没必要罩住侧栏。
 * - `ChatWorkspaceProvider` 在**最外层**（`SidebarProvider` 之上）：会话列表
 *   在侧栏里、消息区在内容区里，两者是兄弟节点，「当前是哪通对话、要不要
 *   新建」这个状态只能提到它们共同的祖先。见 `chat-workspace-context.ts`。
 */

import { Suspense, lazy, useCallback, useState } from "react"

import { AppSidebar } from "@/components/app-sidebar"
import { AppStateProvider } from "@/components/app-state-provider"
import { MobileTabBar } from "@/components/mobile-tab-bar"
// 设置抽屉是「点开才需要」的重子树：七个分区里有模型表单、MCP 编辑、RAG 开关、
// 用量图表。静态 import 意味着从没打开过设置的人也要为它下载并解析 —— 拆出去，
// 首包只留一个空占位（fallback 用 null：抽屉出现前没有任何东西要占位）。
const SettingsDialog = lazy(() =>
  import("@/features/settings/settings-dialog").then((m) => ({ default: m.SettingsDialog })),
)
import { TopBar } from "@/components/top-bar"
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar"
import { TooltipProvider } from "@/components/ui/tooltip"
import { ChatWorkspaceProvider } from "@/features/chat/chat-workspace-provider"
import { useAppState } from "@/lib/app-state"
import { ChatPage } from "@/features/chat/chat-page"
import { AskPage } from "@/features/rag/ask-page"
import { RagWorkspaceProvider } from "@/features/rag/rag-workspace-provider"
import { RagPage } from "@/features/rag/rag-page"
import { KnowledgePage } from "@/features/knowledge/knowledge-page"
import { DEFAULT_TAB, getTab, TABS, type TabId } from "@/lib/tabs"

/** tab → 页面组件。用 Record 而不是 if 链，少一处会漏掉的分支。 */
const PAGES: Record<TabId, () => React.ReactElement> = {
  chat: ChatPage,
  knowledge: KnowledgePage,
  search: RagPage,
  ask: AskPage,
}

/**
 * 哪些页面要「离开后仍然留在树上」。
 *
 * 对话 / 检索 / 问答三页都是"用户刚刚产出的东西"：消息、命中列表、答案。
 * 切走再回来必须还在，否则等于把用户干过的活抹掉。
 *
 * 知识库**不保活**：它每次打开都该是库里最新的样子（别处也可能改了数据，
 * 比如对话页的 Agent 刚建了一份工单、或者另一台机器上传了文档）。保活的话
 * 就会看到一个可能已经过期的列表，而"列表和库里不一致"正是这一页要解决的问题。
 * 代价是切过去要重新拉一次 —— 22 条记录、20 ms，值得。
 *
 * 2026-11-16：原来还有第五页「运行状态」，也不保活（被隐藏的容器里图表会量到
 * 0 尺寸，recharts 会一直刷 `width(0) and height(0)` 警告）。那一页已经删掉：
 * 用量与账单搬进设置弹窗的「使用量与账单」分区，`/metrics` 原文那条留在后端
 * 端点里给运维用。删掉之后 `TabId` 只剩四个值，这条注释的适用范围也只剩知识库。
 */
const KEEP_ALIVE: ReadonlySet<TabId> = new Set<TabId>(["chat", "search", "ask"])

/**
 * 设置抽屉的宿主。单独一个组件是因为 `App()` 本身在 `<AppStateProvider>` **外面**
 * （provider 是它渲染出来的），在那里调 `useAppState()` 会抛「必须在 provider 内部使用」。
 *
 * 为什么要有这一层而不是直接写 `<SettingsDialog />`：抽屉被 React.lazy 拆成了独立
 * chunk，挂载即下载。从没点开过设置的人不该为七个分区的代码付这份流量，所以要在
 * provider 内部读 `settingsMounted` 再决定渲染。
 */
function SettingsHost() {
  const { settingsMounted } = useAppState()
  if (!settingsMounted) {
    return null
  }
  return (
    <Suspense fallback={null}>
      <SettingsDialog />
    </Suspense>
  )
}

export default function App() {
  const [activeTab, setActiveTab] = useState<TabId>(DEFAULT_TAB)
  // 已经挂载过的页面。只增不减，按首次访问顺序追加。
  const [mounted, setMounted] = useState<TabId[]>([DEFAULT_TAB])
  const tab = getTab(activeTab)

  const selectTab = useCallback((next: TabId) => {
    setActiveTab(next)
    setMounted((current) =>
      current.includes(next) ? current : [...current, next]
    )
  }, [])

  // 问答页的「同页上下文」只跳一个固定方向，所以这里收窄成无参回调。
  const openSearchTab = useCallback(() => {
    selectTab("search")
  }, [selectTab])

  // 侧栏里点话题 / 点「新对话」时切到对话页。
  const openChatTab = useCallback(() => {
    selectTab("chat")
  }, [selectTab])

  // 检索页顶部的「管理知识库文档」入口。收窄成无参回调的理由同上。
  const openKnowledgeTab = useCallback(() => {
    selectTab("knowledge")
  }, [selectTab])

  return (
    <AppStateProvider>
      {/* TooltipProvider 必须包住整棵树：这一版 sidebar.tsx 的 SidebarProvider
          并没有内建它，而 SidebarMenuButton 只要传了 `tooltip` 就会渲染 Radix
          Tooltip —— 缺 Provider 会直接抛错、整页白屏。 */}
      <TooltipProvider>
        {/* ChatWorkspaceProvider 必须在 SidebarProvider 之上：侧栏里的
            <ChatSessionNav> 与内容区里的 <ChatPage> 都要读它。 */}
        <ChatWorkspaceProvider onOpenChat={openChatTab}>
          {/* h-svh + overflow-hidden：把整个外壳的高度锁成视口高度。
              不锁的话 SidebarProvider 只有 `min-h-svh`，内容一多就整页变高，
              页面跟着滚动 —— 对话页的输入框就固定不住了（实测输入框会随
              页面滚出视口）。锁住之后由内容区自己滚。 */}
          <SidebarProvider className="h-svh overflow-hidden">
            <AppSidebar activeTab={activeTab} onSelectTab={selectTab} />
            <SidebarInset className="min-h-0 min-w-0 overflow-hidden">
              <TopBar tab={tab} />
              {/* min-w-0 必须有：否则内部的长表格会把整个 main 撑宽，
                  在 390px 下产生横向滚动。
                  min-h-0 + flex-1 让内容区拿到"视窗剩余高度"这个确定值：
                  对话页要把输入框钉在底部，它需要知道可用高度到底有多高。
                  普通页面内容更高时由这层自己滚（overflow-y-auto）。

                  注意这里**没有**内边距：各页自己写 `mx-auto ... px-6`，
                  列宽由页面决定。见文件头「布局」一节。

                  也没有 gap：保活页在树上始终是兄弟节点，加 gap 只会影响被
                  `hidden` 掉的那些（不可见），对可见布局零收益。 */}
              <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto">
                <RagWorkspaceProvider
                  onOpenSearch={openSearchTab}
                  openKnowledge={openKnowledgeTab}
                >
                  {TABS.map((item) => {
                    const Page = PAGES[item.id]
                    const active = item.id === activeTab
                    // 非保活页：只在当前 tab 时挂载，切走即卸载。
                    if (!KEEP_ALIVE.has(item.id)) {
                      return active ? <Page key={item.id} /> : null
                    }
                    // 保活页：访问过一次就长期留在树上，靠类名切换可见性。
                    if (!mounted.includes(item.id)) {
                      return null
                    }
                    return (
                      <div
                        key={item.id}
                        className={
                          active
                            ? "flex min-h-0 min-w-0 flex-1 flex-col"
                            : "hidden"
                        }
                      >
                        <Page />
                      </div>
                    )
                  })}
                </RagWorkspaceProvider>
              </div>
              {/* 窄屏底部导航。它是最后一个 flex 子项，不是浮层：
                  自己占 56px，内容区自动缩到它上面。宽屏由 `md:hidden` 隐藏。 */}
              <MobileTabBar activeTab={activeTab} onSelectTab={selectTab} />
            </SidebarInset>
            <SettingsHost />
          </SidebarProvider>
        </ChatWorkspaceProvider>
      </TooltipProvider>
    </AppStateProvider>
  )
}

/**
 * App 布局骨架：侧栏 + 顶栏 + 单列内容区 + 窄屏底部导航。
 * 对话/检索/问答页首次访问后保活（`hidden` 类隐藏：`flex` 的 display 压过 `[hidden]` 属性）；
 * 知识库页不保活，每次打开重拉。
 */

import { Suspense, lazy, useCallback, useState } from "react"

import { AppSidebar } from "@/components/app-sidebar"
import { AppStateProvider } from "@/components/app-state-provider"
import { MobileTabBar } from "@/components/mobile-tab-bar"
// 设置抽屉是重子树，拆成独立 chunk：没点开过设置的人不必下载。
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

/** 保活页：对话/检索/问答切走再回来内容仍在；知识库不保活，每次打开都该是最新的。 */
const KEEP_ALIVE: ReadonlySet<TabId> = new Set<TabId>(["chat", "search", "ask"])

/** 设置抽屉宿主：在 `AppStateProvider` 内部读 `settingsMounted`，未点开过就不下载懒加载 chunk。 */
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

  const openSearchTab = useCallback(() => {
    selectTab("search")
  }, [selectTab])

  const openChatTab = useCallback(() => {
    selectTab("chat")
  }, [selectTab])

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
                    // 非保活页：切走即卸载。
                    if (!KEEP_ALIVE.has(item.id)) {
                      return active ? <Page key={item.id} /> : null
                    }
                    // 保活页：访问过就留在树上，靠类名切可见性。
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

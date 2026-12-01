/**
 * 页面清单：侧栏、顶栏与 tab 切换的唯一来源；数组顺序即侧栏顺序，也决定默认打开哪一页。
 */

import {
  DatabaseIcon,
  MessageSquareIcon,
  MessageSquareQuoteIcon,
  SearchIcon,
  type LucideIcon,
} from "lucide-react"

export type TabId = "chat" | "knowledge" | "search" | "ask"

export type TabDef = {
  id: TabId
  /** 侧栏与顶栏共用的标题，1–3 个词。 */
  title: string
  /** 顶栏按钮的原生提示文字，一句话。 */
  description: string
  icon: LucideIcon
  /** 只保留一个分组；渲染端按组遍历，所以这个字段不能去掉。 */
  group: "ask"
}

/** 分组顺序与标题。侧栏按这个顺序渲染。 */
export const TAB_GROUPS: Array<{ id: TabDef["group"]; label: string }> = [
  { id: "ask", label: "对话与检索" },
]

export const TABS: TabDef[] = [
  {
    id: "chat",
    title: "对话",
    description: "与模型对话",
    icon: MessageSquareIcon,
    group: "ask",
  },
  {
    id: "knowledge",
    title: "知识库",
    description: "管理已入库的文档",
    icon: DatabaseIcon,
    group: "ask",
  },
  {
    id: "search",
    title: "检索",
    description: "检索文档片段",
    icon: SearchIcon,
    group: "ask",
  },
  {
    id: "ask",
    title: "问答",
    description: "带引用的回答",
    icon: MessageSquareQuoteIcon,
    group: "ask",
  },
]

export const DEFAULT_TAB: TabId = "chat"

export function getTab(id: TabId): TabDef {
  // TABS 是常量表、id 是闭合联合，这里不可能落空；兜底只为满足严格空检查。
  const found = TABS.find((tab) => tab.id === id)
  return found ?? TABS[0]
}

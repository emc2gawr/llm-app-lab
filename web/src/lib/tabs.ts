/**
 * 页面的单一事实来源。
 *
 * 侧栏、顶栏、App.tsx 的 tab 切换全部从这里读，避免出现
 * "侧栏写 检索问答、顶栏写 RAG" 这种同一页面两个名字的情况。
 *
 * 顺序即侧栏内的显示顺序（按 group 分组），也决定默认打开哪一页。
 *
 * 2026-11-09 调整：Web UI 保留四页 ——「对话」「检索」「问答」「运行状态」。
 * 原先的「结构化抽取」「M1 验收」两页已删除（连 features/ 目录一起），
 * 后端端点仍在、旧版单页 `/` 仍是它们的入口，只是这个 React 界面不再重复提供。
 * 「检索问答」拆成「检索」「问答」两页：两件事的输入输出不同，拆开后
 * 各自只有一个主体，不用在一屏里滚过前面两个区块才看到自己要的东西；
 * 参数栏与检索结果靠 `RagWorkspaceProvider` 共享，切过去不会丢。
 * 「运行状态」保留：计费 / token / 熔断这些运营数据是日常要看的东西。
 */

import {
  ActivityIcon,
  MessageSquareIcon,
  MessageSquareQuoteIcon,
  SearchIcon,
  type LucideIcon,
} from "lucide-react"

export type TabId = "chat" | "search" | "ask" | "ops"

export type TabDef = {
  id: TabId
  /** 侧栏与顶栏共用的标题，1–3 个词。 */
  title: string
  /** 顶栏按钮的原生提示文字，一句话。 */
  description: string
  icon: LucideIcon
  group: "ask" | "ops"
}

/** 分组顺序与标题。侧栏按这个顺序渲染。 */
export const TAB_GROUPS: Array<{ id: TabDef["group"]; label: string }> = [
  { id: "ask", label: "对话与检索" },
  { id: "ops", label: "运行" },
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
  {
    id: "ops",
    title: "运行状态",
    description: "用量与运行指标",
    icon: ActivityIcon,
    group: "ops",
  },
]

export const DEFAULT_TAB: TabId = "chat"

export function getTab(id: TabId): TabDef {
  // TABS 是常量表，id 是闭合联合类型，所以这里不可能落空；
  // 兜底只是为了满足严格空检查。
  const found = TABS.find((tab) => tab.id === id)
  return found ?? TABS[0]
}

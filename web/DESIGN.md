# UI 重构设计规范（assistant-ui 语言 + 三栏外壳）

> 本文件是本次 UI 重构的**唯一视觉真源**。所有并行改动都必须落在这套语言里，
> 不允许各页自己发明样式。视觉参照：assistant-ui（MIT License，
> https://github.com/assistant-ui/assistant-ui），其组件已 vendor 到
> `web/src/components/assistant-ui/elements/`。
>
> **布局已于 2026-11-15 按用户批准的 demo v2 重做**（原先是"左栏 5 项导航 +
> 顶栏 + 内容通铺"，现在见 §2）。改布局不是换色，改的是空间结构。

## 1. 为什么要改（诊断）

旧内部用 ReUI `Frame`：`外框 bg-muted/50 → 内卡 bg-card` **两层结构**，
一个面板同时存在 2 个背景色、2 圈圆角、2 条 1px 边框。整页铺开后：

- 每个区块都在互相抢注意力，屏幕上没有"安静"的地方；
- 相邻面板内边距差 2px，看起来"没对齐"；
- 圆角靠乘法阶梯（`--radius-lg: var(--radius)` 那种），大圆角失控。

assistant-ui 的做法正相反：**只有一层纸**，靠留白 + 字重分级，颜色只用来标状态。

## 2. 外壳布局（这一节是结构，不是样式）

```
SidebarProvider
 └ Sidebar (w-[15rem] = 240px, collapsible="icon")
    ├ SidebarHeader  品牌行：size-6 rounded-lg bg-foreground 方块 + "LLM App Lab"
    │                右侧 ml-auto 的「新对话」圆钮（size-7 圆形，MessageSquarePlusIcon）
    ├ 导航三项        知识库 / 检索 / 问答     ← 在话题列表**上方**
    ├ 分隔线          mx-2 my-1 h-px bg-border/60
    ├ 「新对话」整行   isActive = activeTab === "chat"
    ├ ChatSessionNav  话题列表（今天 / 昨天分组），吃掉剩余高度
    └ SidebarFooter   NavUser：两行「设置」+ 副标题「3 个供应商 · 运行状态」
 └ SidebarInset
    ├ TopBar         h-12，无底色无下边框（内容区已是一整片）
    ├ 内容区          flex-1 overflow-y-auto，**不加任何 padding**
    └ MobileTabBar   h-14，仅 <768px 显示，是 flex 子项不是 fixed 浮层
```

四条结构纪律：

1. **导航只剩三项**（知识库/检索/问答）。「对话」通过「新对话」+ 话题条目进入；
   「运行状态」「模型提供商」「MCP 服务器」三件**平级**放在 NavUser 菜单里
   （页脚点击「设置」展开）—— 它们不是并列的侧栏导航目标。
2. **内容区不加 padding**。每一页自己在最外层写 `mx-auto w-full max-w-[Nrem] px-6`，
   居中相对视口成立。在这个容器上加 `p-3` 会让居中偏一个缩进量，设计稿对不上。
3. **窄屏导航是 flex 子项，不是 `fixed`**。`MobileTabBar` 自己占 56px 高度，
   内容区自动缩到它上面 —— 所有页面都不需要补 `pb-16` 之类的"底部安全距离"。
   宽屏用 `md:hidden` 藏掉。
4. **每页的内容宽度分四档**（`mx-auto` 居中）：

| 页面 | 内容宽度 |
| --- | --- |
| 对话 / 问答 | `max-w-[36rem]` |
| 知识库 / 检索 | `max-w-[52rem]` |
| 运行状态 | `max-w-[76rem]` |

## 3. 五条硬规则

### 规则 1：一层纸，不做双层容器

容器就是一张纸，直接用 `paper` 配方 + `rounded-2xl`：

```
div/section.cn(paper, "min-w-0 rounded-2xl")   ← 一张纸
  ├ 标题行    flex items-baseline justify-between gap-3 px-4 pt-3.5
  ├ 内容      px-4 pb-4 pt-3
  └ 分隔      border-t border-border/60            [可选]
```

`paper` 配方（真源在 `@/components/assistant-ui/elements/surfaces`，**逐字照抄**）：

```
bg-background border border-border/60 dark:bg-popover
```

> 历史上的 `Panel`（`@/components/panel`）与 ReUI `Frame`、`KpiTile` 三个模块
> **已全部删除**（importers 归零）。现在没有统一的容器组件：需要纸的地方
> 自己 `cn(paper, "min-w-0 rounded-2xl")`，`ops-sections.tsx` 里把它收成了
> 本地常量 `block`。不要再新建第四种容器封装。

- 禁止在纸里面再套 `Card` / 另一个带 border 的圆角块。
- 列表行之间用 `divide-y divide-border/60` 或直接靠 `gap`，**不要每行一个卡片**。
- 允许的例外：纸**内部**的交互元素（输入框、按钮、可选中的行）
  可以用 `field` 那一档淡底。

### 规则 2：两档表面，不要第三档

| 档 | class 配方 | 用在哪 |
| --- | --- | --- |
| `paper` | `bg-background border border-border/60 dark:bg-popover` | 页面级容器（Panel）、浮起菜单 |
| `field` | `bg-foreground/[0.04] dark:bg-foreground/[0.06]` | 输入框、代码块、参数块、只读值、行悬停 |

不要用 `bg-muted` / `bg-card` / `bg-accent` 做第三种底色 —— 这套设计里
`--muted` 只用于文字降级（`text-muted-foreground`），不用于填充。
需要"比背景深一点"时一律用 `foreground/[0.04]`（不动 token，明暗都自动对）。

### 规则 3：字重分级只有三档，标题用字号不用粗体

| 角色 | class |
| --- | --- |
| 对话空态主问候 | `text-center text-[28px] font-medium leading-tight tracking-tight` |
| 页面 h1 | `text-[19px] font-medium tracking-tight` |
| 区块标题（面板 h2 / 卡片标题） | `text-[13.5px] font-medium tracking-tight` |
| 正文（对话、问答答案） | `text-[13.5px] leading-[1.8]`（中文更松） |
| 常规正文 | `text-[13px]` 或继承 |
| 次要说明 | `text-xs text-muted-foreground` |
| 微标签（分组标题、mono 数字） | `text-[11px]` |

- **不要用 `font-semibold` / `font-bold` 做层级**。这套语言里层级靠字号 + 颜色深浅。
- 唯一允许 semibold 的地方是真正需要强调的数字（KPI 值也只用 `font-medium`）。
- 行高：正文用默认；紧凑区（列表行、工具行）用 `leading-none` 或 `leading-tight`；
  中文段落用 `leading-relaxed`。
- 侧栏日期分组标题用 `text-[11px] text-muted-foreground`（重量级靠 `font-mono` 而非字号）。
  全站唯一还在用 `text-[10.5px]` 的是 RAG 三处的 mono 百分比徽标
  （`ask-section.tsx`、`search-hits.tsx`、`search-section.tsx`）——它们是
  等宽数字，10.5px 才能和 13px 正文的基线对齐，不要再扩散到别处。

### 规则 4：圆角只有 4 档

| 值 | 用途 |
| --- | --- |
| `rounded-full` | 按钮、chip、头像、开关、建议胶囊、分段控件 |
| `rounded-2xl` | 页面容器（Panel）、浮起菜单、空态图标块、**对话输入框** |
| `rounded-xl` | 内嵌的 field 块、代码块、骨架、侧栏行 |
| `rounded-lg` | 小徽标兜底、品牌方块 |

**不要写 `rounded-[20px]` / `rounded-[1.75rem]` / `rounded-[26px]` 这种魔数。**
（旧版曾把对话输入框做成 `rounded-[26px]` 药丸，用户已否决，现在是 `rounded-2xl`。）

### 规则 5：颜色只标状态，不标装饰

- 蓝 `text-blue-500 dark:text-blue-400` = 正在流式输出 / 活动中的步骤
  （对应 `surfaces.tsx` 导出的 `live` 常量，直接 import 用它）；淡蓝底
  `bg-blue-500/[0.08] text-blue-600 dark:text-blue-400` 用于 chip
- 绿 `text-emerald-500` = 已完成、成功；chip 用
  `bg-emerald-500/[0.08] text-emerald-600 dark:text-emerald-400`
- 红 `text-red-600 dark:text-red-400` + 淡红底 `bg-red-500/[0.06] dark:bg-red-500/10` = 失败
- 琥珀 **不再使用**：旧审批卡那套 amber 配色全部换成红（destructive）或 neutral。
- 其余一切用前景/背景的透明度阶：`text-foreground`、`text-foreground/70`、
  `text-foreground/60`、`text-muted-foreground`。

**不要用 `text-destructive`** —— 直接写 `text-red-600 dark:text-red-400`，
这样浅色/深色对比度都可控（`--destructive` 在深色下偏亮）。

### 规则 6：对话输入区是圆角矩形，不是药丸

```
form
 └ div.composer-box.rounded-2xl            ← rounded-2xl border border-border/60
    │                                       bg-background shadow-sm shadow-black/[0.02]
    │                                       focus-within:border-foreground/20
    │                                       dark:bg-popover dark:shadow-black/20
    ├ 占位/输入行   独占一行：px-4 pt-3.5 text-[13.5px] leading-relaxed
    │               占位色 text-muted-foreground/60
    └ 工具行        flex items-center gap-1.5 overflow-hidden px-2 pb-2 pt-2
        ├ 左：工作区 / 参数 chip（ghost 药丸 h-7）
        └ 右：模型选择 + 发送（shrink-0）
```

- **占位文字独占一行**，工具行在它下面 —— 这是这一版最重要的识别特征，
  把输入框做成一行药丸是旧的、已被否决的形态。
- 空态时输入框贴着问候语（`mt-7`），**整体垂直居中**；有内容后才改 `absolute`
  贴底 + 渐变遮罩 `pointer-events-none absolute inset-x-0 bottom-0 h-32
  bg-gradient-to-t from-background via-background/90 to-transparent`。
- 发送按钮（`.send-btn`）：

| 状态 | class |
| --- | --- |
| 可发送 | `grid size-7 place-items-center rounded-full bg-foreground/[0.10] text-foreground hover:bg-foreground/[0.16]` |
| 流式中 | 同底，图标换 `SquareIcon`（停止） |
| 不可发送 | `bg-foreground/[0.06] text-muted-foreground`，无 hover |

**发送键不是墨色实心块** —— `ink-btn`（`bg-foreground text-background`）留给
审批卡的"允许一次"这种一次性确认动作。

- 图标切换用 `iconSwap` / `iconSwapIn` / `iconSwapOut` 三件套做交叉淡入，
  **不要**用条件渲染直接换图标（会闪）。

## 4. 动效纪律

全部从 `surfaces.tsx` / `tw-shimmer` 里取，不要自己写 keyframes：

| 需求 | 用什么 |
| --- | --- |
| "生成中"文字流光 | `<ShimmerLabel active>文本</ShimmerLabel>` |
| 折叠/展开 | `collapsePanel`（高度过渡，配 Radix Collapsible） |
| 图标切换 | `iconSwap` + `iconSwapIn` / `iconSwapOut` |
| 标签文案切换 | `<SwapLabel active={0\|1}>[...]</SwapLabel>`（宽度自适应） |
| 入场 | `fade-in slide-in-from-bottom-1 animate-in fill-mode-both duration-500` |
| 列表项错峰入场 | 加 `style={{animationDelay: `${120 + i * 70}ms`}}` |

- 时长上限：`duration-200`（交互）/ `duration-300`（面板）/ `duration-500`（入场）。
- 缓动统一 `ease-[cubic-bezier(0.32,0.72,0,1)]`（面板）或
  `ease-[cubic-bezier(0.2,0,0,1)]`（图标）。
- **每个视图最多一次入场动画**。不要给表格行、20 项以上的列表加交错入场。
- 所有过渡都要带 `motion-reduce:transition-none` / `motion-reduce:animate-none`。

## 5. 组件映射表（旧 → 新）

| 旧实现 | 新实现 |
| --- | --- |
| `Panel`（Frame 双层） | `Panel`（已重写，单层 paper）— API 不变 |
| `StateEmpty`（shadcn Empty 虚线框） | 已重写：圆角淡底图标块 + 居中 |
| `StateError`（边框 + 浅红） | 已重写：`bg-red-500/[0.06]` 无边框 |
| `KpiTile`（24px semibold） | 已删除。运行状态页改成页面级 KPI 横带（22px medium + 标签在上） |
| `PageHeader`（18px semibold） | 已重写：19px medium |
| 侧栏 5 项导航 + 顶栏 | 侧栏「导航三项 + 新对话 + 话题」，顶栏只留页名与状态 |
| 工具调用列表（shadcn Collapsible） | `ToolGroup` / `ToolTimeline`（来自 vendor） |
| 审批卡（shadcn Alert + amber） | `ApprovalCard`（来自 vendor，state 驱动） |
| 空对话页（BoxIcon 大图标） | `EmptyState` + `EmptyStateGreeting` + `EmptyStateSuggestion` |
| 消息下方复制/重试（裸 Button） | 抄 vendor `MessageActions` 的词汇（`ghostButton size-7` 圆钮交叉淡入），本地实现，不 import |
| 模型选择（shadcn Select） | 抄 `ComposerModelTrigger` 风格：`h-7 rounded-full px-2 text-[12px]` + 状态点 |
| 流式打字光标 | vendor 有 `StreamingText`，但**本项目中英文混排不适用**（它按空格切词，中文整段会算成一个"词"）→ 用 `ShimmerLabel` 表达"正在输入" |
| 加载中（Skeleton） | `Skeleton` 用于列表；`ShimmerLabel` 用于"正在输入"这类短语 |

## 6. 尺寸与间距基线

- 面板内边距：`px-4`，头 `pt-3.5`，体 `pb-4`
- 面板间距（页面纵向堆叠）：`gap-4`
- 列表行：`px-3.5 py-2`（紧凑）/ `px-4 py-2.5`（常规）；侧栏行 `h-8 px-2.5`
- 按钮高度：`h-7`（工具行/紧凑）/ `h-8`（常规）/ `size-7`（纯图标圆钮）
- 图标尺寸：`size-4`（行内）/ `size-3.5`（小字旁）/ `size-5`（移动端 tab bar）
- 最小可读字号：`text-[11px]`，**不要再写 `text-[10px]`**
  （RAG 三处 mono 百分比徽标 `text-[10.5px]` 是唯一例外，见规则 3）
- 中文排版：正文行高要 `leading-relaxed`，对话/问答正文 `leading-[1.8]`
- 侧栏宽度：固定 `w-[15rem]`（240px）。话题行标题 `text-[13px]`，
  右侧时间戳 `text-[11px] tabular-nums`

## 7. 开工前必读

- 容器配方真源：`web/src/components/assistant-ui/elements/surfaces.tsx`（122 行，全是常量）
- vendor 元素目录 `web/src/components/assistant-ui/elements/`（52 个 ts/tsx）
  **只当参考词汇用**，实际被 import 的只有 `surfaces.tsx`（15 处）与
  `empty-state.tsx`（1 处）。其余 50 个文件不要直接 import ——
  `tool-call`/`tool-group`/`tool-timeline`/`approval-card` 需要的数据结构
  与本地 `ToolStep` 不匹配，照抄观感、本地实现更省。
- 四个地基里**只剩两个还在**：`page-header.tsx`、`state.tsx`（不要再改）。
  `panel.tsx` 与 `kpi-tile.tsx` 已删除（见规则 1 的说明）。
- 布局真源（改布局时照这个抄）：`E:\learn\_webui_stage\demo\index.html` 与
  `E:\learn\_webui_stage\demo\demo.css`（用户已批准，起在 8099 端口）
- **`@apply` 必须写在 `@layer components { ... }` 里**。写在层外时它的优先级
  高于 Tailwind 的 utilities 层，会把同一元素上的 `hidden` / `sm:*` / `lg:*`
  一起压掉（本项目在 demo 里为此连踩三次）。`ui/*.tsx` 里同理。

## 8. 验收门槛（每个改动都要过）

```bash
# 单独类型检查（并发安全，不写共享 tsbuildinfo）
bash /mnt/e/learn/_webui_stage/ops/aui-tc.sh

# lint 必须仍是 10 warnings 0 errors，且这 10 条全部落在没改过的文件里
bash /mnt/e/learn/_webui_stage/ops/aui-lint-rules.sh
```

- **新增的 0 条 lint warning**（10 条基线全是既有的、不许增加；其中 9 条在 `ui/` 与
  `assistant-ui/` 下的第三方文件里，剩 1 条在自写的 `src/hooks/use-mobile.ts`——
  它改不动，`matchMedia` 的订阅只能在 effect 里同步 setState）
- **新增的 0 个依赖**
- **`web/src/components/ui/*.tsx` 仍是 33 个文件**（不许加也不许删）
- 不碰 `src/lab/**`（后端）、不碰 `web/src/lib/api.ts`（协议层）
- 目视验收：`bash /mnt/e/learn/_webui_stage/ops/aui-live2.sh`（API **8000** +
  vite **5173**，proxy 只认 8000），截图必须用
  `browser_take_screenshot({scale:"device"})` —— 本机 DPR 1.75，
  `scale:"css"` 会让 1px 边框在截图上消失（是失真不是缺陷）

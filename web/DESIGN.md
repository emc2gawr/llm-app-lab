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
    └ SidebarFooter   NavUser：两行「设置」+ 副标题「3 个提供商」，点一下直接开弹窗
 └ SidebarInset
    ├ TopBar         h-12，无底色无下边框（内容区已是一整片）
    ├ 内容区          flex-1 overflow-y-auto，**不加任何 padding**
    └ MobileTabBar   h-14，仅 <768px 显示，是 flex 子项不是 fixed 浮层
```

四条结构纪律：

1. **导航只剩三项**（知识库/检索/问答）。「对话」通过「新对话」+ 话题条目进入；
   配置与运营信息（模型提供商 / 向量与精排 / MCP 服务器 / 使用量与账单 / 访问令牌）
   全部收在页脚那个「设置」按钮后面 —— **点一下直接打开居中弹窗**，中间没有
   下拉菜单（2026-11-16 按用户要求删掉，见 §9.6）。它们不是并列的侧栏导航目标。
2. **内容区不加 padding**。每一页自己在最外层写 `mx-auto w-full max-w-[Nrem] px-6`，
   居中相对视口成立。在这个容器上加 `p-3` 会让居中偏一个缩进量，设计稿对不上。
3. **窄屏导航是 flex 子项，不是 `fixed`**。`MobileTabBar` 自己占 56px 高度，
   内容区自动缩到它上面 —— 所有页面都不需要补 `pb-16` 之类的"底部安全距离"。
   宽屏用 `md:hidden` 藏掉。
4. **每页的内容宽度分四档**（`mx-auto` 居中）：

| 页面 | 内容宽度 |
| --- | --- |
| 对话 | 默认 576px，两侧可拖 480–1440px（`use-chat-column-width.ts`） |
| 问答 | `max-w-[36rem]` |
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
| 折叠/展开 | `collapsePanel`（配 Radix Collapsible）。**收起是瞬时的**：`display:none` 断掉 Radix 的高度自反馈闭环，见该常量上方注释 |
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
| 工具调用列表（shadcn Collapsible） | `features/chat/tool-steps.tsx` 的 `ToolSteps`（本地实现；vendor 的 `tool-group` 数据结构对不上，只用它的观感） |
| 审批卡（shadcn Alert + amber） | `features/chat/approval-card.tsx` 的 `ApprovalCard`（本地实现，`state` 驱动） |
| （新增）待办清单 | `features/chat/todo-panel.tsx` 的 `TodoPanel`：挂在输入框上方、`max-w-[26rem]`、零项时不渲染、有 `in_progress` 时默认展开 |
| （新增）对话列宽 | `features/chat/use-chat-column-width.ts`：480–1440px，两条 16px 命中区，悬停才显 3px 竖条 |
| 空对话页（BoxIcon 大图标） | `EmptyState` + `EmptyStateGreeting` + `EmptyStateSuggestion` |
| 消息下方复制/重试（裸 Button） | 抄 vendor `MessageActions` 的词汇（`ghostButton size-7` 圆钮交叉淡入），本地实现，不 import |
| 模型选择（shadcn Select） | 抄 `ComposerModelTrigger` 风格：`h-7 rounded-full px-2 text-[12px]` + 状态点 |
| 流式打字光标 | vendor 有 `StreamingText`，但**本项目中英文混排不适用**（它按空格切词，中文整段会算成一个"词"）→ 用 `ShimmerLabel` 表达"正在输入" |
| 加载中（Skeleton） | `Skeleton` 用于列表；`ShimmerLabel` 用于"正在输入"这类短语 |

## 6. 尺寸与间距基线

- 面板内边距：`px-4`，头 `pt-3.5`，体 `pb-4`
- 面板间距（页面纵向堆叠）：`gap-4`
- 列表行：`px-3.5 py-2`（紧凑）/ `px-4 py-2.5`（常规）；侧栏行 `h-8 px-2.5`
- 待办面板：头部 `px-3.5 py-2`、列表 `gap-1.5 px-3.5 py-2`、列表最大高 `max-h-44`
- 按钮高度：`h-7`（工具行/紧凑）/ `h-8`（常规）/ `size-7`（纯图标圆钮）
- 图标尺寸：`size-4`（行内）/ `size-3.5`（小字旁）/ `size-5`（移动端 tab bar）
- 最小可读字号：`text-[11px]`，**不要再写 `text-[10px]`**
  （RAG 三处 mono 百分比徽标 `text-[10.5px]` 是唯一例外，见规则 3）
- 中文排版：正文行高要 `leading-relaxed`，对话/问答正文 `leading-[1.8]`
- 侧栏宽度：固定 `w-[15rem]`（240px）。话题行标题 `text-[13px]`，
  右侧时间戳 `text-[11px] tabular-nums`

## 7. 开工前必读

- 容器配方真源：`web/src/components/assistant-ui/elements/surfaces.tsx`（122 行，全是常量）
- vendor 元素目录 `web/src/components/assistant-ui/elements/`（2 个 ts/tsx：surfaces / empty-state）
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

# lint 必须仍是 4 warnings 0 errors，且这 4 条全部落在没改过的文件里
bash /mnt/e/learn/_webui_stage/ops/aui-lint-rules.sh
```

- **新增的 0 条 lint warning**（4 条基线全是既有的、不许增加；其中 3 条在 `ui/`
  （`badge` / `button` / `sidebar`），剩 1 条在自写的 `src/hooks/use-mobile.ts`——
  它改不动，`matchMedia` 的订阅只能在 effect 里同步 setState）
- ~~新增的 0 个依赖~~
  **2026-11-18 由用户明确豁免一次**：对话正文要渲染 Markdown，自己写解析器
  要处理围栏代码、GFM 表格、嵌套列表和流式期间未闭合的 ``` ，成本远超用一个
  成熟解析器。新增了 `react-markdown` / `remark-gfm` / `remark-breaks` 三个
  （`dependencies` 13 → 16，产物 654.86 kB → 824.68 kB，gzip 195.73 → 247.73）。
  这条门槛本身仍然有效，别把它当成「以后随便加」。
- **`web/src/components/ui/*.tsx` 现在是 23 个文件**（W12 删掉 10 个从未被引用的；不许加也不许删）
- ~~不碰 `src/lab/**`（后端）、不碰 `web/src/lib/api.ts`（协议层）~~
  **这条只在纯外观改动时成立**。2026-11-16 的设置在需求上必须改后端
  （运行期换 embedding / reranker 模型），突破的范围与理由见 §9.4
- 目视验收：`bash /mnt/e/learn/_webui_stage/ops/aui-live2.sh`（API **8000** +
  vite **5173**，proxy 只认 8000），截图必须用
  `browser_take_screenshot({scale:"device"})` —— 本机 DPR 1.75，
  `scale:"css"` 会让 1px 边框在截图上消失（是失真不是缺陷）

## 9. 2026-11-16：设置面板改成居中弹窗

这一轮把「右侧抽屉 + 顶部三个 tabs」换成 unsloth / DeepSeek Harness 那种
**居中大弹窗 + 左侧分类导航 + 右侧分节内容**，并顺带重做了模型提供商页、
新增了「向量与精排」「使用量与账单」两个分区、删掉了原来的「运行状态」整页。

### 9.1 `ui/` 仍是 23 个文件 —— 居中弹窗复用了 `sheet.tsx`

没有新建 `ui/dialog.tsx`（那会是第 34 个）。`sheet.tsx` 本身就是 `radix-ui`
的 `Dialog` 封装，居中只是另一组定位类，所以给 `SheetContent` 的 `side` 加了
第四个之外的取值：`"center"`。

关键是 `data-side={side}` 写在元素上，所有 `data-[side=*]:*` 是**元素属性
选择器**而不是 Radix 状态 —— 加一段 `data-[side=center]:*` 就干净地生效了，
不需要和已有的 `data-[side=right]:*`（`inset-y-0` / `right-0` / `h-full` /
`w-full` / `sm:w-3/4` / `sm:max-w-lg`）在 tailwind-merge 里硬碰硬。

全站仍然只有一套 Dialog 实现，焦点捕获 / Esc / `aria-modal` 不用写第二遍。

### 9.2 设置弹窗的焦点回焦：`onOpenAutoFocus` 捕获 + `onCloseAutoFocus` 归还

**踩过的坑（两次）**：

1. 一开始把「记住谁打开了我」写在 `onOpenChange(true)` 里。但设置弹窗是
   **受控**的（`open={settingsOpen}`），由 `openSettings(tab)` 直接 setState
   打开，`onOpenChange(true)` **从不触发** → `openerRef` 永远是 `null`。
2. 归还焦点用 `requestAnimationFrame` 也不行：Radix 在**退场动画结束后**才跑
   自己的 `onCloseAutoFocus`，它晚于那一帧，会把刚还回去的焦点冲成 `BODY`。

正确做法（现在的实现）：
- 在 `onOpenAutoFocus` 里捕获 `document.activeElement` —— 这一刻焦点还在
  触发者身上，是唯一可靠的捕获点；
- 在 `onCloseAutoFocus` 里 `event.preventDefault()` 后自己 `opener.focus()`，
  抢在 Radix 默认行为（找不存在的 `DialogTrigger`）之前。

### 9.3 浅色主题的 `--chart-1..5` 改成灰阶

`ui/analytics-chart.tsx` 的注释一直写着「本项目主题是纯 neutral（`--chart-1..5`
全是灰阶）」，但那只在**深色**成立。浅色仍是 shadcn 默认的彩色（橙 / 青 / 蓝 /
黄 / 琥珀），而 `DEFAULT_GRADIENT` 取 `--chart-2` → `--chart-4`，正好是青→黄的
**装饰性渐变**，违反规则 5「颜色只标状态，不标装饰」。

现在浅色五档是镜像灰阶 `oklch(0.28/0.4/0.5/0.58/0.66 0 0)`，白底对比度
14.59 / 9.21 / 6.00 / 4.28 / 3.11，渐变两端都过 WCAG 3:1。深色五档不动
（16.97 / 11.96 / 8.85 / 6.15 / 4.49）。

### 9.4 §8 的纪律被突破了：本轮**碰了后端与协议层**

§8 原来写「不碰 `src/lab/**`、不碰 `web/src/lib/api.ts`」——那条是**W8 的 UI
重构阶段纪律**，前提是「这一轮只动外观」。本轮不是：用户要的是「设置里能选
向量模型 / 精排模型，可以接本地也可以接 API」，这必须有运行期可改的后端配置。
所以突破是需求带来的，不是走偏：

- `src/lab/` 新增 `rag_settings.py`（落 `data/rag.json`）与
  `api/rag_settings_routes.py`（`GET/PUT/DELETE /admin/settings/rag` +
  `POST /admin/settings/rag/models:discover`），改了 `api/errors.py`、
  `core/errors.py`、`api/rag_deps.py`、`rag/rerank/pipeline.py`、`api/main.py`、
  `api/provider_routes.py`（草稿态发现）、`core/usage.py`（`UsageRecord` 加
  `created_at`）
- `web/src/lib/api.ts` 加了两类契约：RAG 设置（`fetchRagSettings` /
  `saveRagSettings` / `clearRagSettings` / `discoverRagModels`）与草稿态发现
  （`discoverDraftProviderModels`）；`RecentUsage` 加 `created_at`

**没有破的三条**：`ui/*.tsx` 23 个（W12 删 10 个未引用件）、0 个新依赖（还顺手删掉了
`react-resizable-panels`）、lint 仍 4 warnings / 0 errors（125 files，基线随之更新）。

### 9.5 「运行状态」整页删除

`web/src/features/ops/` 四个文件 986 行整体删除，`TabId` 从五值收到四值
（`chat` / `knowledge` / `search` / `ask`）。使用量与账单**不再是独立页面**，
作为设置弹窗的一个分区存在（`web/src/features/usage/`）。

连带的影响：`use-ops-data.ts` 是全站唯一持续打后端的钩子，它的
`reportHealth` 纠正能力由 `features/usage/use-usage-data.ts` 接过（同样只在
`network_error` 时报 `false`，401 说明后端活着，不能报）。

### 9.6 页脚「设置」不再弹下拉菜单

页脚那个「设置」原来展开一个 `DropdownMenu`：顶部一行后端状态，中间五个分区
入口（模型提供商 / 向量与精排 / MCP 服务器 / 使用量与账单 / 访问令牌），底部
一条「重新检测」。现在**点一下直接打开居中弹窗**，落在「模型提供商」分区。

三条理由：

1. **同一件事被选了两遍**。菜单里那五项在弹窗左栏都是同一个集合，用户还得先
   认出「我要的那件事在菜单第几行」，再在弹窗里确认高亮对不对。
2. **菜单会糊住内容**。它是侧栏最底下一行往上弹的，展开高度正好盖住对话输入框
   左下角（工作目录 chip 就在那儿）—— 而这个 chip 恰恰是最常看的位置之一。
3. **「重新检测」不需要这一层**。顶栏本来就有 `RefreshCwIcon`，而且旁边常显
   状态圆点，比菜单顶部那行状态更容易看见。菜单删掉后，那颗按钮补上了
   `refreshWorkspace()`（原来「重新检测」会顺带刷工作目录），语义仍然是"把
   界面上靠后端读出来的东西对齐一遍"。

连带删掉的东西：

- `use-mcp-servers.ts` 的 `enabled` 选项。它的唯一用途是让页脚菜单在展开前
  不拉列表，菜单没了这个分支就永远走 `true`，留着只会让人以为它还有用。
- 页脚按钮上的 `ChevronsUpDownIcon`（暗示"这里能展开"的箭头）。既然点了就跳
  弹窗，箭头会误导成"先展开再说"，所以只留 `SettingsIcon`。

窄屏还有一处必须保住的顺序：**先 `setOpenMobile(false)` 再 `openSettings()`**。
窄屏侧栏本身就是 `SidebarProvider` 里那个 `Sheet`，同样是 `z-50`；不收起的话
它和后打开的弹窗会叠在一起，用户看到的是两个遮罩。

## 10. 2026-11-18：对话正文改 Markdown 渲染

对话档与任务档的正文共用 `web/src/features/chat/markdown-text.tsx` 的
`MarkdownText`。改之前正文是 `whitespace-pre-wrap` 的纯文本 —— 模型写的列表、
代码块、表格全变成一坨原文，`**加粗**` 连星号一起显示。

### 10.1 安全边界（三件都不能松）

- **没有 `dangerouslySetInnerHTML`**。`react-markdown` 把 Markdown 转成 React
  元素，不是 HTML 字符串。
- **不装 `rehype-raw`**。`react-markdown` 默认 `skipHtml`，加上没装 raw 插件，
  模型吐的 `<script>` / `<img onerror>` 一律当**纯文本**显示，永远进不了 DOM。
  这是整套渲染里最要紧的一条：正文内容是模型生成的，等同于不可信输入。
- **链接走默认的 `defaultUrlTransform`**：只放行 `http:` / `https:` / `mailto:`
  / `ircs:` / `xmpp:` 与相对路径，`javascript:`、`data:`、`vbscript:` 全部被
  替换成空串。外链另加 `target="_blank" rel="noopener noreferrer"`。

### 10.2 视觉：把 Markdown 的语义映射回本文件的三条规则

浏览器默认的 Markdown 样式会直接违反规则 3 与规则 5，所以每个块都自己映射：

| Markdown | 映射 | 依据 |
| --- | --- | --- |
| `**粗体**` | `font-medium` + `text-foreground` | 规则 3：层级靠字号与颜色，`700` 在这套语言里等于第三档字重 |
| `#` ~ `######` | `17 / 15 / 14 / 13.5 / 13.5 / 13px`，全部 `font-medium` | 规则 3：标题用字号分级，不用粗体 |
| 围栏代码块 | `rounded-xl` + `field` 底色 + `codeScroll`/`codeSurface` | 规则 4（代码块属 `rounded-xl`）、规则 2（代码块属 `field` 档） |
| 行内码 | `rounded-lg` + `bg-foreground/[0.06]` | 规则 4 的小徽标档；`dark:` 提到 `/[0.1]` |
| 勾选框 | 自绘 `12px` 方框 + `CheckIcon` | 原生 `<input disabled checked>` 观感突兀，且 `checked` 不带 `onChange` 会让 React 打只读警告 |
| 链接 | `underline decoration-foreground/30`，不加装饰色 | 规则 5：颜色只标状态 |
| 分隔线 | `border-border/60`，`my-6`（气泡内 `my-4`） | 规则 2：不引入第三档表面 |
| 表格 | `codeScroll` 横向滚动，`th`/`td` 只用 `border-border/60` 与 `/40` | 同上 |

整个文件**没有一处 `font-semibold` / `font-bold`**。代码块不做语法高亮（没引
shiki）—— 只给等宽字体、语言标签和复制按钮，头部结构照搬 `terminal-block.tsx`。

### 10.3 流式期间的三条降级（都是有意为之）

1. **未闭合的 ``` 会把后面全部当代码块**。这是 CommonMark 的行为，`react-markdown`
   照做。可接受：闭合成对之后下一次渲染就恢复正常，且代码块头部显示的是语言名
   而不是错误内容。**不要为此在流式期间做正则预处理** —— 那会把代码块里真正的
   ``` 也当成围栏。
2. **每帧重解析全文**。`react-markdown` 没有增量解析，回复变长后每帧的解析成本
   线性上升。当前回复规模（几千字）下无感；真要优化也是先上虚拟滚动，不是在
   解析器上打补丁。
3. **`remark-breaks`**：CommonMark 把单个换行当空格合并，改渲染前正文是
   `whitespace-pre-wrap`（换行可见）。不补这条插件就成了**观感退步**。它只影响
   段内换行，不影响代码块与表格。

### 10.4 用户消息也要渲染

用户会在对话里贴报错、贴代码、写列表 —— 只把助手侧渲染成 Markdown 会让用户
消息看起来像"没渲染成功"。所以两条链路共用同一个组件，只用一个 `compact` 布尔
切排版松紧（气泡内边距只有 14px，正文那套段落间距会把气泡撑得很空）。

### 10.5 这一轮真机才发现的 bug（记下来别再犯）

**列表圆点消失**。GFM 会给含任务项的整个 `<ul>` 加 `contains-task-list`；最初
按 `<ul>` 的类决定 `list-none`，于是混排列表（普通项 + 任务项）里普通项的圆点
被整表关掉。判据必须下沉到 `<li>`：`task-list-item` 才是那个带勾选框的条目。
`tsc` 与 `oxlint` 都发现不了这类问题 —— 这就是为什么规则要求**真机截图**。

## 11. 网关管理台的版式（2026-11-30）

管理台（`/console/`）**不是**对话界面的延伸，它有一套自己的外壳规则。规则 1「一屏只有一层纸」仍然约束「不要在一层容器里再套一层同等级容器」，但**纸的边界画在哪一层**两者不同：

| | 对话界面（`/app/`） | 网关管理台（`/console/`） |
|---|---|---|
| 页面外壳 | 一张纸（`paper`）包住整屏内容 | **平铺**：页面本身没有边框、没有圆角、没有底色 |
| 分块容器 | 纸内部不再套卡片，用 `divide-y` / `border-t` 分隔 | **每个块自己一圈细边框**（`rounded-xl border border-border/60 bg-card`） |
| 为什么 | 对话是「一屏一件事」，纸的边界就是内容边界 | 管理台是「表格 + 筛选 + 写操作」的密集页面，块与块是并列的信息单元；整屏再套一层圆角框会变成「框里再框」，正是用户说的「丑爆了」 |

具体到实现：

- 比例与间距：内容最大宽 `max-w-5xl` 居中，页头（标题 + 说明 + 右侧动作簇）在平铺区域里，不与块共用边框。
- 块头三件套：`Panel` 的头部固定「标题 / 说明 / 右侧动作」，说明可以省略，但**标题与动作的位置不能换**（七个页面用同一个组件，换位置就会有的对齐有的不对齐）。
- KPI 卡：`StatCard`（标签小字 + 22px 等宽数字 + 可选脚注），一行 3–4 张，卡之间 `gap-3`。同一屏里不要同时出现「KPI 卡」和「药丸读数」两种主读数形态。
- 筛选条与表格：筛选用 `FilterBar`（浅底、无阴影），表格用 `TableShell`（卡片边框 + 横向滚动 + 底栏「总计 / 每页行数 / 翻页」）；表格行用 `divide-y`，不要每行一张卡。
- **文案**：只写「事实 + 下一步做什么」。界面上不出现接口路径、文件名、决策编号、工程口径词（进程内 / 落盘 / 游标 / 闭集 / 熔断器之类改成白话）。解释「为什么这么设计」的段落写进文档与代码注释，不写进屏幕。
- 动效：块与块之间不做入场动画；悬停只改颜色（`transition-colors`），新增块时不需要再加一条 transition。

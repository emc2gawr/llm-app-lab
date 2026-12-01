# Web UI

对话界面 **MustBknown**（`/app/`）与网关管理台（`/console/`）：React 19 + Vite 8 + Tailwind 4 + shadcn，两个独立入口共用一个 `web/` 工程。

对话界面五个页面覆盖后端全部能力 —— **对话**（流式 / 非流式对照、Agent 工具调用、审批、待办清单面板、可拖列宽、多轮上下文、服务端会话持久化）、**知识库**（上传入库 / 列表 / 删除）、**检索**（三模式检索 + 索引模型信息条）、**问答**（强制引用 + 三种拒答语义 + 可选回答模型）、**运行状态**（用量账本 / 熔断 / 并发 / Prometheus 指标）。设置抽屉负责访问令牌、模型提供商与 MCP 服务器。

后端把构建产物挂到 `/app/`，`GET /` 只做一次 302 跳转到 `/app/`（旧的单文件调试页已删除）。

**本文件讲构建、目录、技术选型与局限；视觉约定（容器、字号、颜色、动效、组件映射）归 [`DESIGN.md`](DESIGN.md)**，那是重构后的唯一视觉真源。两者分工不重叠：想知道"为什么这里只有一层纸"，看 DESIGN.md；想知道"为什么没有 react-router"，看这里。

## 状态

实测口径（`find -name '*.ts' -o -name '*.tsx'` + `wc -l`，2026-12-02，W12 删掉 64 个不可达文件之后）：

| 分层 | 文件 | 行数 |
|---|---|---|
| 自写（`features/` + `components/` 顶层 + `lib/` + `hooks/` + `App.tsx` + `main.tsx`） | 98 | 22,752 |
| shadcn 基件（`components/ui/`） | 23 | 2,992 |
| vendor（`components/assistant-ui/`，含 2 个 elements） | 4 | 302 |
| **`web/src` 合计** | **125** | **26,046** |

构建产物（`VITE_BASE=/app/`，2026-12-02）：首屏 JS **549.04 kB（gzip 164.12 kB）**、CSS 142.19 kB（gzip 26.9 kB）；按需加载 `markdown-text` 169.49 kB、`settings-dialog` 87.04 kB、预取 `dist-C` 37.71 kB，另有 5 个 Geist 字体分片（合计 76.42 kB）与 `index.html` 1.85 kB。

- `tsc -b` 严格模式全绿（`strict` + `noUnusedLocals` + `noUnusedParameters` + `verbatimModuleSyntax` + `erasableSyntaxOnly`）
- `oxlint` 116 条规则：**4 warnings / 0 errors**，扫描 125 个文件。4 条里 3 条来自第三方（`ui/` 的 `badge` / `button` / `sidebar`），剩下 1 条是自写的 `hooks/use-mobile.ts`（`react(set-state-in-effect)`，`matchMedia` 只能这样读）。这是基线，多一条即回归
- **没有单元测试或组件测试**，全部靠构建期检查 + 手工浏览器验证（见「质量与局限」）

## 快速开始

需要 Node 24（CI 与 `Dockerfile` 的 `web` stage 都用 `node:24`）和 pnpm。仓库里没有 `packageManager` 字段也没有 `.nvmrc`，本地 pnpm 版本由 `corepack` 自己解析；CI 用 `pnpm/action-setup` 钉死 12.18.0 —— 因为 corepack 的默认值会随它自身版本漂移，同一次提交两天后可能跑出不同产物。

```bash
corepack enable && pnpm install

# 开发：vite 跑 5173，代理 /v1 /admin /healthz /metrics 到后端 8000
pnpm dev

# 后端另开一个终端
uv run uvicorn lab.api.main:app --host 0.0.0.0 --port 8000
```

打开 <http://127.0.0.1:5173/>。后端没起也能打开，只是每组数据会显示「无法连接到服务」并给出重试。

```bash
pnpm build      # tsc -b && vite build
pnpm lint       # oxlint
pnpm preview    # 预览构建产物
```

生产构建要给 `VITE_BASE=/app/`，否则资源路径与后端挂载点对不上：

```bash
VITE_BASE=/app/ pnpm build      # 产物在 dist/，由 Dockerfile 的 web stage 产出
```

### 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `VITE_BASE` | `/` | 资源前缀。生产由 Dockerfile 传 `/app/` |
| `VITE_BACKEND` | `http://127.0.0.1:8000` | 开发期代理目标 |

`VITE_*` 会被内联进产物，**不要往里放密钥**。

## 五个页面

页面定义在 `src/lib/tabs.ts`（单一事实来源），`App.tsx` 按 `useState<TabId>` 切换，没有路由库。

| 页面 | 内容 | 后端 |
|---|---|---|
| 对话 | 居中单列，宽度可拖（480–1440px，双击复位）；两档模式（对话 / 任务），任务档才提供工具；输入框贴底浮起，其上方常驻待办面板 | `POST /v1/chat/completions`、`POST /v1/agent/chat`、`/v1/chat/conversations` |
| 知识库 | 上传入库 → 文档表格 → 删除 | `POST /v1/documents`、`GET /v1/documents`、`DELETE /v1/documents/{id}` |
| 检索 | 参数栏（返回条数 / 模式 / 精排）→ 命中列表 + 索引信息条 | `GET /v1/search`、`GET /v1/index-info` |
| 问答 | 参数栏 → 提问 → 答案 + 引用 + 三种拒答的差异化呈现 | `POST /v1/ask` |
| 运行状态 | 页首一行 KPI 读数带（请求数 / 累计成本 / 平均延迟 / 总 token / 熔断器）+ 累积成本曲线 + 单次延迟曲线 + 熔断与并发 + 日志追踪 + 按模型与最近请求明细 + Prometheus 原文 | `/admin/usage`、`/admin/resilience`、`/metrics` |

侧栏导航只有三项（知识库 / 检索 / 问答）；「对话」由「新对话」按钮和话题条目进入，「运行状态」收在页脚设置菜单里 —— 前者是内容，后者是排障入口，都不该和日常三页抢占同一列视线。设置抽屉里三页平级：访问令牌 / 模型提供商 / MCP 服务器。

**检索与问答共享一套参数**（`RagWorkspaceProvider`），因为后端两个端点接受同一组 `top_k / mode / rerank`。问答页点「同页上下文」会跳到检索页并带上命中的 section。

页面保活：对话 / 检索 / 问答离开时不卸载（切回来消息、草稿、结果都还在）；知识库与运行状态故意不保活 —— 前者每次打开都该是库里最新的样子，后者本来就是个"看当下"的页面。另外自绘图表在 `display:none` 容器里量到 0 尺寸，保活反而需要在重新可见时补一次尺寸同步，不值当。

## 网关管理台（`/console/`）

第二个入口，源码在 `src/console/` 与 `src/features/console/`，构建配置是
`web/console.html` + [`vite.console.config.ts`](vite.console.config.ts)：

```bash
pnpm dev:console      # 5174，页面是 /console.html
pnpm build:console    # 产物在 dist-console/，index.html 由插件从 console.html 改名而来
```

- **为什么另起一个入口而不是同一份 SPA 里加路由**：两个界面的心智完全不同 —— 对话是「一屏一件事」的单列纸面，管理台是「表格 + 筛选 + 写操作」的密集页面；共用入口会让任何一方的全局样式改动都波及另一方。
- **hash 路由**（`src/console/router.tsx`，`useSyncExternalStore` + `hashchange`，无路由库）：静态挂载没有 SPA fallback，刷新 `/console/providers` 会 404；`#/providers` 永远落在同一份 index.html 上。
- **七个页面**：仪表盘（用量 / 韧性 / HTTP 层 / 审计概览 / 余额）、渠道（只读清单 → 后来补上写操作、余额、连通性测试、模型发现）、模型（按来源分组 + 价格收录状态）、日志（读 `GET /admin/usage` 的落盘历史，游标分页 + 筛选）、账单（按模型成本 + 余额）、审计（动作 / 结局筛选 + `before_id` 翻页）、系统（健康检查、工作目录、熔断器逐行状态、并发与超时）。
- **令牌门**：启动先读 `/healthz` 的 `auth_required`，需要令牌时挡一张卡；任何 `/admin/*` 返回 401 都会把门放回来（`TOKEN_CHALLENGE_EVENT`），令牌与对话界面共用 `localStorage["lab.apiToken"]`。
- **写操作的二次确认与审计**：删除渠道、覆盖已保存的密钥都要多一步确认；后端在 `provider_routes.py` / `mcp_routes.py` 的创建、修改、删除之后各落一条 `config.change`（只记字段名与「密钥有无」，不记值）。
- **版式**：平铺页面 + 块自带边框（借 new-api 的分工），与对话界面的「一层纸」不同，原因与边界写在 [`DESIGN.md`](DESIGN.md) 第 11 节。

## 技术选型与代价

| 选择 | 理由 | 代价 |
|---|---|---|
| **React 19 + Vite 8** | 后端已有静态挂载能力，Vite 构建一条命令 | 入口 549 kB 仍超过 500 kB 告警线（markdown / 设置抽屉已按需加载，但要再小得继续拆） |
| **不用 react-router** | 5 个平级页面且共享 session 状态；用 `useState<TabId>` 省掉 SPA fallback、state 序列化和侧栏高亮同步 | 刷新只能停在 `/app/`，`/app/ask` 这类深链接 404 |
| **shadcn（源码级复制）而非组件库依赖** | 组件进仓库，可读可改，不跟版本升级打架 —— 这次重构就是靠它直接改了基件的表面、字号与圆角（现存 9 个在文件头留了 `UPSTREAM NOTE`，逻辑一行未动） | 23 个组件 2,992 行不计入自写行数；W12 删掉 10 个从未被引用的；9 个已偏离上游，`shadcn add` 重新生成会覆盖掉这些改动 |
| **vendor assistant-ui 元素，只借词汇不借依赖** | `paper` / `field` / `inkButton` / `ShimmerLabel` 这套配方有现成真源，抄常量比自创一套便宜 | W12 收敛成 4 个文件 302 行（2 个元素 + 2 个 hook），全部真的被 import；原先 55 个纯参考文件已删 |
| **不做统一容器组件** | 曾经的 `Panel` / ReUI `Frame` / `KpiTile` 三层封装全部删除，改由各页 `cn(paper, "…")` 拼装 —— 容器多一层，圆角和内边距就多一处能对不齐的地方 | 没有单一入口可以做"全站统一改密度"，要改得逐页改 |
| **Tailwind 4 + 语义 token** | 深浅色靠 token 自动反色，不写 `green-500` 这类硬编码 | 主题是纯中性灰阶，**没有 success / warning 语义色**，状态只能靠图标 + 文案 + 三个手写色区分 |
| **oxlint 而非 ESLint** | 快（125 文件 23 ms），且 116 条规则够用 | 没有 type-aware 规则（要另装 `oxlint-tsgolint`） |
| **自己写 `ThemeProvider`，不用 `next-themes` 的** | `next-themes` 靠往 DOM 插 `<script>` 做首屏防闪，但 React 客户端渲染插的 script 浏览器不执行（React 19 还会警告）。守卫只能写在 `index.html` 里 | 多维护 84 行；`next-themes` 仍是依赖（`ui/sonner.tsx` 用它的 `useTheme`），概念上有两个主题来源 |
| **图表手写，不用 recharts** | 这里只要两张折线（累积成本、单次延迟），而 recharts 会带进 d3 的一整棵依赖树；改用 `ui/analytics-chart.tsx`（481 行，手写 SVG path + CSS 变量渐变）后，颜色直接跟着主题 token 走，不再有第二套调色板 | 没有坐标轴、没有 tooltip 定位库、没有响应式重排 —— 每加一种图形都要自己算路径，绝对值只能退到标题行右侧用文字补 |

## 目录结构

```
web/src/
├── main.tsx                    # ThemeProvider + App + ThemedToaster
├── App.tsx                     # 外壳：SidebarProvider + 页面保活切换（KEEP_ALIVE）
├── index.css                   # 主题 token + 圆角阶梯 + shimmer 引入（勿改）
├── lib/
│   ├── api.ts                  # 全部端点 + 手写 SSE 解析 + 错误归一（1,773 行）
│   ├── app-state.ts            # 全局健康状态 + 令牌 + 设置页签（SettingsTab 联合在这里）
│   ├── format.ts               # 金额 / 时长 / 数字 / 百分比格式化
│   ├── tabs.ts                 # 5 个页面的定义（唯一事实来源）
│   ├── theme.ts                # 主题状态（纯 TS，无组件）
│   └── utils.ts                # 一行：re-export cn
├── hooks/
│   └── use-mobile.ts           # 768px 断点（侧栏 / 底部 tab bar 共用）
├── components/
│   ├── app-sidebar.tsx         # 侧栏：品牌 / 三页导航 / 新对话 / 话题列表 / 页脚菜单
│   ├── nav-user.tsx            # 页脚设置菜单：运行状态 / 模型提供商 / MCP 服务器 / 重新检测
│   ├── top-bar.tsx             # 顶栏：侧栏开关 / 页名 / 健康圆点 / 主题 / 令牌
│   ├── mobile-tab-bar.tsx      # 窄屏 <768px 底部导航（flex 子项，不是 fixed 浮层）
│   ├── app-state-provider.tsx  # 健康检查 / 令牌 / 抽屉开关（含 authRequired）
│   ├── page-header.tsx         # 页面标题（text-xl medium + tracking-tight）
│   ├── state.tsx               # 空 / 载 / 错三态，全部 in-region
│   ├── theme-provider.tsx      # 自己写的主题层（不用 next-themes 的 Provider）
│   ├── theme-toggle.tsx        # 深浅色切换
│   ├── themed-toaster.tsx      # sonner 的薄封装
│   ├── ui/                     # 23 个 shadcn 基件（9 个留了 UPSTREAM NOTE，见技术选型）
│   └── assistant-ui/           # vendor：57 文件 / 7,237 行，只当参考词汇
│       ├── elements/           # 2 个元素（surfaces + empty-state，都被 import）
│       └── utils/              # useIsomorphicLayoutEffect 等
└── features/
    ├── chat/                   # 15 文件 5,477 行：对话页 / 会话列表 / 工具轨迹 / 审批卡 / 待办面板 / 工作区 / 列宽 / 模型选择
    ├── knowledge/              # 3 文件 583 行：知识库页 / 文档表格 / 数据钩子
    ├── ops/                    # 4 文件 986 行：KPI 与表格 / 图表 / 页面 / 数据钩子
    ├── rag/                    # 15 文件 2,489 行：上传 / 检索 / 问答 / 共享参数 / 索引信息条
    └── settings/               # 5 文件 1,994 行：设置抽屉 / 提供商 / MCP 服务器 / 两个数据钩子
```

**已删除的模块**（文档里若再出现即是过期）：`components/panel.tsx`、`components/kpi-tile.tsx`、`components/reui/frame.tsx`。三个都归零了 importers，容器职责搬进各页的 `cn(paper, …)`。

## 关键实现

### 手写 SSE 解析（`lib/api.ts`）

不能用 `EventSource`——它只能发 GET，而对话是 `POST` + JSON body。所以是 `fetch` + `ReadableStream` 手写，必须处理四种边界：

1. 帧以 `data: <json>\n\n` 分隔，**帧可能跨 TCP 包**，最后一段要留给下一轮；
2. 后端每 15 秒发 `: ping\n\n` 心跳注释行，必须以 `:` 开头跳过（否则 `JSON.parse("ping")` 直接抛）；
3. 正常结束是 `data: [DONE]\n\n`；
4. **出错时 HTTP 200 早已发出**，错误以流内 `data: {"error":{...}}` 形式出现——这条最容易被忽略，因为它违反「状态码表示结果」的直觉。

Usage 帧（`choices: []`）在 `[DONE]` 之前到达，是流式调用能进账本的唯一来源。客户端中途断开时拿不到 usage，这一次就不记账——**宁可账本少一行，不要账本里有一行估计值**。

### 错误归一（`ApiError`）

后端错误体是 `{"error":{"code","message","request_id","detail"}}`，前端 `ErrorCode` 联合共 36 种。前端全收敛成一个类，按 `code` 分支而不是 HTTP 状态码：

- `internal_error` / `config_error` → 只显示「服务内部错误，已记录」+ 请求号，**不显示 `detail`**（里面可能有 SQL 片段）；
- 非 JSON 的 502/503/504（Vite 代理或网关的 HTML 错误页）→ 归成「无法连接到后端服务」，而不是「内部错误」。**这一步是必要的**：最初把解析失败兜底成 `internal_error`，结果后端没起时页面显示「服务内部错误」，把真实原因盖住了。

### 令牌与设置抽屉

存 `localStorage["lab.apiToken"]`，只在请求头带 `X-API-Token`。读写在 `try/catch` 里（隐私模式下 `localStorage` 会抛）。

`API_TOKEN` 留空时令牌入口**根本不渲染** —— `/healthz` 返回 `auth_required: false`，`AppStateProvider` 把它透到 `authRequired`，设置抽屉在这种情况下降级成单页（只剩「模型提供商」），连 tablist 都不画。理由：一个填了也没用的输入框，比没有这个输入框更让人困惑；反过来，配了 token 却不显示入口，用户 401 之后只能开 devtools 写 localStorage。

抽屉支持直达某一页（`openSettings("token")` / `openSettings("providers")` / `openSettings("mcp")`），所以顶栏、页脚菜单、各页面的「去配置」引导都指向同一个组件。

### 主题

`localStorage["theme"] ∈ light | dark | system`，缺省跟随 `prefers-color-scheme`。首屏防闪靠 `index.html` 里那段同步脚本（在 CSS 与 React 之前执行），`ThemeProvider` 只负责后续状态与 DOM 同步；系统偏好用 `useSyncExternalStore` 读，不用 `useEffect` + `setState`（后者会多渲染一次，且触发 `react(set-state-in-effect)`，把 lint 基线打破）。

### 一层纸（2026-11 重构的核心）

旧版用 ReUI `Frame`：`外框 bg-muted/50 → 内卡 bg-card` 两层结构，一个面板同时有 2 个背景色、2 圈圆角、2 条 1px 边框。整页铺开后没有任何安静的地方，相邻面板内边距差 2px 看起来像没对齐。

现在只有**一层纸**：`cn(paper, "rounded-2xl")`，`paper` = `bg-background border border-border/60 dark:bg-popover`。列表行之间用 `divide-y divide-border/60` 或纯 `gap`，**绝不每行一个卡片**。字重层级只靠字号，`font-semibold` 全站禁用。具体配方见 [`DESIGN.md`](DESIGN.md) 第 3 节的硬规则。

这条改动没有新增任何抽象：删掉三层封装之后，需要纸的地方直接拼 `cn(paper, …)`。

## 质量与局限

构建期三道闸：

```bash
pnpm exec tsc -b          # 类型 / 未使用变量 / verbatimModuleSyntax
pnpm exec oxlint          # 必须恰好 4 warnings（第三方基线），0 errors
VITE_BASE=/app/ pnpm build
```

**没有单元测试或组件测试。** 这是当前最大的质量缺口。全部验证靠把页面真渲出来看——这套手工流程抓到了 13 个 `tsc` 与 lint 完全看不见的缺陷（整页白屏、Frame 嵌套、Y 轴刻度被裁、卡中卡、错误时空气泡永久转圈、`<form>` 里按钮默认 submit 导致多发请求等）。

要补的话，`vitest` 优先覆盖 `lib/format.ts`（纯函数）与 `lib/api.ts` 的 SSE 解析（协议边界最好测）。**没写是排期问题，不是不知道该怎么测。**

其它已知局限：

- 入口 549 kB 仍超过 500 kB 告警线；
- `ui/` 的 10 个未引用基件已在 W12 删除（`avatar`、`breadcrumb`、`bubble`、`card`、`empty`、`item`、`message`、`resizable`、`scroll-area`、`tabs`）；`checkbox` 仍被 provider 表单使用，所以留着。现在 23 个基件全部有引用；
- vendor 收敛成 4 个文件 302 行（`surfaces.tsx`、`empty-state.tsx` + `use-copy-to-clipboard`、`useIsomorphicLayoutEffect`），全部被 import。原来那 55 个「词汇参考」已删，lint 基线随之从 10 降到 4（剩下 3 条在 `ui/badge`、`ui/button`、`ui/sidebar`）；升级 assistant-ui 时按需再 vendor；
- 「一层纸」原来是组件级约定（`Panel`），现在只是文件级约定 —— 没有任何机制阻止下一处再套一层 `Card`，只能靠 review；
- `lib/api.ts` 里 `extract()`（`/v1/extract`）**没有任何页面调用**：结构化抽取目前只有端点与测试（原先唯一的界面入口是后端那个单页调试台，已随 `page.py` 删除），React 端只是把端点留了口子。它和另外 46 个导出函数同在 1,773 行文件里，读代码时容易误以为是死代码；
- 精排在本机环境永远 `applied=false`（本地 reranker 不返回 `logprobs`），所以「精排开关」只能对比「关 = `null` / 开 = `false` + 原因」；
- 390px 验证了不横向滚动与抽屉铺满，但没验证触控目标尺寸；
- 对话列表与消息体在 `chat_conversations` / `chat_messages` 里，**没有分页**：列表默认 100 条（后端夹在 1–500），消息一次全量返回。会话数量到几千条时要加游标分页。

## 相关文档

| 文件 | 内容 |
|---|---|
| [`DESIGN.md`](DESIGN.md) | 视觉约定（263 行）：外壳布局、五条硬规则、字号/圆角档位、动效纪律、组件映射、验收门槛 |
| [`../README.md`](../README.md) | 后端与 API 总览（含 `/app` 挂载点与 `API_TOKEN` 用法） |
| [`../eval/README.md`](../eval/README.md) | 评测口径与报告索引（前端本身不参与评测） |

仓库外还有一份过程文档（不在 git 里）：Web UI 全周期回顾，含 7 模块规划与实际结果对照、后端契约速查。

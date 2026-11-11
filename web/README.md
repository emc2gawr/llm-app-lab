# Web UI

`llm-app-lab` 的浏览器控制台：React 19 + Vite 8 + Tailwind 4 + shadcn/ReUI。

四个页面覆盖后端全部能力——**对话**（SSE 流式与非流式对照、多轮上下文、服务端会话持久化）、**检索**（上传入库 + 三模式检索 + 索引模型信息条）、**问答**（强制引用 + 三种拒答语义 + 可选回答模型）、**运行状态**（用量账本 / 熔断 / 并发 / Prometheus 指标）。

后端把构建产物挂到 `/app/`，旧单文件调试页仍在 `/`（`src/lab/api/page.py`，被测试逐字节断言，不可改）。

## 状态

自写 **51 文件 / 8,936 行**，第三方 **33 文件 / 3,861 行**（shadcn 组件 32 个 + ReUI Frame）。构建产物 **JS 565 kB（gzip 173 kB）/ CSS 123 kB（gzip 19 kB）**。

- `tsc -b` 严格模式全绿（`strict` + `noUnusedLocals` + `verbatimModuleSyntax`）
- `oxlint` 116 条规则：**6 warnings / 0 errors**，全部来自第三方文件（`ui/button`、`ui/tabs`、`ui/badge`、`ui/sidebar`、`reui/frame`、`hooks/use-mobile`）。这 6 条是基线，多一条即回归
- **没有单元测试或组件测试**，全部靠构建期检查 + 手工浏览器验证（见「质量与局限」）

## 快速开始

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

## 四个页面

页面定义在 `src/lib/tabs.ts`（单一事实来源），`App.tsx` 按 `useState<TabId>` 切换，没有路由库。

| 页面 | 内容 | 后端 |
|---|---|---|
| 对话 | 无边框聊天布局，输入框钉在底部；可切换流式 / 非流式（这是 SSE 与非 SSE 的对照组） | `POST /v1/chat/completions` |
| 检索 | 上传入库 → 参数栏（返回条数 / 模式 / 精排）→ 命中列表 | `POST /v1/documents`、`GET /v1/search` |
| 问答 | 参数栏 → 提问 → 答案 + 引用卡片 + 三种拒答的差异化呈现 | `POST /v1/ask` |
| 运行状态 | KPI + 成本曲线 + 延迟柱图 + 模型表 + 明细表 + 熔断/并发/超时 + Prometheus 原文 | `/admin/usage`、`/admin/resilience`、`/metrics` |

**检索与问答共享一套参数**（`RagWorkspaceProvider`），因为后端两个端点接受同一组 `top_k / mode / rerank`。问答页点「同页上下文」会跳到检索页并带上命中的 section。

页面保活：对话 / 检索 / 问答离开时不卸载（切回来消息、草稿、结果都还在）；运行状态页故意不保活——图表在 `display:none` 容器里会量到 0 尺寸并刷 recharts 警告，而且它本来就该每次看最新数据。

## 技术选型与代价

| 选择 | 理由 | 代价 |
|---|---|---|
| **React 19 + Vite 8** | 后端已有静态挂载能力，Vite 构建一条命令 | 产物 565 kB 仍未按页 `lazy()` 拆包，构建每次警告 >500 kB |
| **不用 react-router** | 4 个平级页面且共享 session 状态；用 `useState<TabId>` 省掉 SPA fallback、state 序列化和侧栏高亮同步 | 刷新只能停在 `/app/`，`/app/ask` 这类深链接 404 |
| **shadcn（源码级复制）而非组件库依赖** | 组件进仓库，可读可改，不跟版本升级打架 | 32 个组件 3,861 行不计入自写行数；其中 8 个当前没有被引用 |
| **ReUI `Frame` 作为唯一内容容器** | "一种容器家族"：全站卡片边距、圆角、分隔线一致 | 需要自由布局的页面（对话页）必须跳出这个容器 |
| **Tailwind 4 + 语义 token** | 深浅色靠 token 自动反色，不写 `green-500` 这类硬编码 | 主题是纯中性灰阶，**没有 success / warning 语义色**，状态只能靠图标 + 文案区分 |
| **oxlint 而非 ESLint** | 快，且 116 条规则够用 | 没有 type-aware 规则（要另装 `oxlint-tsgolint`） |
| **自己写 `ThemeProvider`，不用 `next-themes` 的** | `next-themes` 靠往 DOM 插 `<script>` 做首屏防闪，但 React 客户端渲染插的 script 浏览器不执行（React 19 还会警告）。守卫只能写在 `index.html` 里 | 多维护 79 行；`next-themes` 仍是依赖（`ui/sonner.tsx` 用它的 `useTheme`），概念上有两个主题来源 |

## 目录结构

```
web/src/
├── main.tsx                    # ThemeProvider + App + ThemedToaster
├── App.tsx                     # 外壳：SidebarProvider + 页面保活切换
├── index.css                   # 主题 token（勿改）
├── lib/
│   ├── api.ts                  # 全部端点 + 手写 SSE 解析 + 错误归一（843 行）
│   ├── format.ts               # 金额 / 时长 / 数字 / 百分比格式化
│   ├── tabs.ts                 # 4 个页面的定义（唯一事实来源）
│   ├── theme.ts                # 主题状态（纯 TS，无组件）
│   └── app-state.ts            # 全局健康状态 + 令牌上下文
├── components/
│   ├── app-sidebar.tsx         # 侧栏：品牌 / 开启新话题 / 4 个页面 / 话题列表 / 底部入口
│   ├── nav-user.tsx            # 左下「模型提供商」入口 + 一句状态摘要
│   ├── app-state-provider.tsx   # 健康检查 / 令牌 / 抽屉开关（含 authRequired）
│   ├── top-bar.tsx             # 顶栏：连接状态 / 主题 / 令牌（authRequired 时才有）
│   ├── panel.tsx               # Frame 的薄封装，统一面板密度
│   ├── state.tsx               # 空 / 载 / 错三态（全部 in-region）
│   ├── kpi-tile.tsx            # KPI 数字
│   ├── page-header.tsx         # 页面标题
│   ├── theme-provider.tsx      # 自己写的主题层（不用 next-themes 的 Provider）
│   ├── theme-toggle.tsx        # 深浅色切换
│   ├── themed-toaster.tsx      # sonner 的薄封装
│   ├── ui/                     # 32 个 shadcn 组件（只装不改）
│   └── reui/frame.tsx          # ReUI Frame（只装不改）
└── features/
    ├── chat/                   # 9 文件 2,322 行：对话页 + workspace 状态 + 会话列表 + 模型选择
    ├── rag/                    # 15 文件 1,999 行：上传 / 检索 / 问答 / 共享参数 / 索引信息条
    ├── ops/                    # 4 文件 763 行：KPI / 表格 / 图表 / 数据钩子
    └── settings/               # 3 文件 849 行：设置抽屉（令牌 + 提供商两页）/ 提供商表单
```

## 关键实现

### 手写 SSE 解析（`lib/api.ts`）

不能用 `EventSource`——它只能发 GET，而对话是 `POST` + JSON body。所以是 `fetch` + `ReadableStream` 手写，必须处理四种边界：

1. 帧以 `data: <json>\n\n` 分隔，**帧可能跨 TCP 包**，最后一段要留给下一轮；
2. 后端每 15 秒发 `: ping\n\n` 心跳注释行，必须以 `:` 开头跳过（否则 `JSON.parse("ping")` 直接抛）；
3. 正常结束是 `data: [DONE]\n\n`；
4. **出错时 HTTP 200 早已发出**，错误以流内 `data: {"error":{...}}` 形式出现——这条最容易被忽略，因为它违反「状态码表示结果」的直觉。

Usage 帧（`choices: []`）在 `[DONE]` 之前到达，是流式调用能进账本的唯一来源。客户端中途断开时拿不到 usage，这一次就不记账——**宁可账本少一行，不要账本里有一行估计值**。

### 错误归一（`ApiError`）

后端错误体是 `{"error":{"code","message","request_id","detail"}}`，`code` 有 24 种。前端全收敛成一个类，按 `code` 分支而不是 HTTP 状态码：

- `internal_error` / `config_error` → 只显示「服务内部错误，已记录」+ 请求号，**不显示 `detail`**（里面可能有 SQL 片段）；
- 非 JSON 的 502/503/504（Vite 代理或网关的 HTML 错误页）→ 归成「无法连接到后端服务」，而不是「内部错误」。**这一步是必要的**：最初把解析失败兜底成 `internal_error`，结果后端没起时页面显示「服务内部错误」，把真实原因盖住了。

### 令牌与设置抽屉

存 `localStorage["lab.apiToken"]`，只在请求头带 `X-API-Token`。读写在 `try/catch` 里（隐私模式下 `localStorage` 会抛）。

`API_TOKEN` 留空时令牌入口**根本不渲染** —— `/healthz` 返回 `auth_required: false`，`AppStateProvider` 把它透到 `authRequired`，设置抽屉在这种情况下降级成单页（只剩「模型提供商」），连 tablist 都不画。理由：一个填了也没用的输入框，比没有这个输入框更让人困惑；反过来，配了 token 却不显示入口，用户 401 之后只能开 devtools 写 localStorage。

抽屉支持直达某一页（`openSettings("token")` / `openSettings("providers")`），所以顶栏、左下菜单、各页面的「去配置」引导都指向同一个组件。

### 主题

`localStorage["theme"] ∈ light | dark | system`，缺省跟随 `prefers-color-scheme`。首屏防闪靠 `index.html` 里那段同步脚本（在 CSS 与 React 之前执行），`ThemeProvider` 只负责后续状态与 DOM 同步。

### 一种容器家族

内容区一律 `Frame`（ReUI），绝不用 `Card`：`FrameHeader` / `FramePanel` / `FrameFooter` 是 `Frame` 的**兄弟节点**，不是嵌套——三者都带 `px`/`py`，嵌套会双层 padding。对话页是唯一例外（它要开放布局，理由写在文件头）。

## 质量与局限

构建期三道闸：

```bash
pnpm exec tsc -b          # 类型 / 未使用变量 / verbatimModuleSyntax
pnpm exec oxlint          # 必须恰好 6 warnings（第三方基线），0 errors
VITE_BASE=/app/ pnpm build
```

**没有单元测试或组件测试。** 这是当前最大的质量缺口。全部验证靠把页面真渲出来看——这套手工流程抓到了 13 个 `tsc` 与 lint 完全看不见的缺陷（整页白屏、Frame 嵌套、Y 轴刻度被裁、卡中卡、错误时空气泡永久转圈、`<form>` 里按钮默认 submit 导致多发请求等）。

要补的话，`vitest` 优先覆盖 `lib/format.ts`（纯函数）与 `lib/api.ts` 的 SSE 解析（协议边界最好测）。**没写是排期问题，不是不知道该怎么测。**

其它已知局限：

- 打包 565 kB 未按页 `lazy()` 拆包，构建仍警告 >500 kB；
- 8 个 shadcn 组件装了没引用（`avatar`、`breadcrumb`、`card`、`checkbox`、`item`、`message`、`resizable`、`scroll-area`）；
- 精排在本机环境永远 `applied=false`（本地 reranker 不返回 `logprobs`），所以「精排开关」只能对比「关 = `null` / 开 = `false` + 原因」；
- 390px 验证了不横向滚动与抽屉铺满，但没验证触控目标尺寸；
- 对话列表与消息体在 `chat_conversations` / `chat_messages` 里，**没有分页**：列表一次最多 200 条，消息一次全量返回。会话数量到几千条时要加游标分页。

## 相关文档

| 文件 | 内容 |
|---|---|
| [`../README.md`](../README.md) | 后端与 API 总览（含 `/app` 挂载点与 `API_TOKEN` 用法） |
| [`../docs/progress.md`](../docs/progress.md) | 逐日进度与「有意未做」清单 |
| [`../docs/decisions-w4.md`](../docs/decisions-w4.md) / [`../docs/decisions-w5.md`](../docs/decisions-w5.md) | RAG 与检索侧的决策冻结，每条都有代价 |

仓库外还有两份过程文档（不在 git 里）：`WebUI-交接文档-v2.md`（6 模块规划与后端契约速查）、`W6.5-周记-2026-11-09.md`（Web UI 全周期回顾）。

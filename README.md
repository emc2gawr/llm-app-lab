# llm-app-lab

## 快速开始

### 从源码

需要 Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)。保存会话、知识库和检索需要 PostgreSQL，可由 Docker Compose 启动。无状态聊天 API 可以独立运行。

```bash
git clone <this-repo> llm-app-lab
cd llm-app-lab

uv sync                                  # 装依赖（含 dev）
cp .env.example .env                     # 模型在设置页配，这里不用填

uv run lab init                          # 建数据目录、写 .env 模板、跑数据库迁移
uv run lab doctor                        # 十二条检查，告诉你还差什么
uv run lab serve                         # 起服务，自动开浏览器
```

`lab serve` 会自己把 Postgres 拉起来（用 Docker Compose）、跑迁移、找一个没被占用的端口、确认服务真的在监听之后再开浏览器。Ctrl+C 退出时只停它这次拉起的容器，之前就在跑的不动。

不想让它管数据库也行，手动起 Postgres 再跑 uvicorn：

```bash
docker compose up -d postgres
uv run uvicorn lab.api.main:app --host 127.0.0.1 --port 8000 --reload
```

打开 <http://127.0.0.1:8000/app/> 是对话界面（MustBknown），<http://127.0.0.1:8000/console/> 是网关管理台；根路径 `/` 直接 302 到 `/app/`，`/docs` 是 Swagger。

### 用 Docker 起全套

```bash
cp .env.example .env                     # 模型起来后在设置页添加
docker compose up -d --build             # app + postgres(pgvector) + redis
```

打开 <http://127.0.0.1:8000/app/> 与 <http://127.0.0.1:8000/console/>，`/healthz` 能查状态。
数据分三处落卷：应用数据（`providers.json`、`settings.json`、三个 SQLite、`uploads/`、`workspaces/`）
在 `llmdata` 卷里挂到容器的 `/app/data`，pgvector 与 redis 分别落 `pgdata` / `redisdata`。

只想跑网关本体（不配 postgres）：

```bash
docker build -t llm-app-lab:local .
docker run -d --name lab -p 8000:8000 -v llm-data:/app/data -e API_TOKEN=换成你的口令 llm-app-lab:local
```

`LAB_DATA_DIR=/app/data` 已经写进镜像，卷挂上去就能直接写配置；**不挂卷**的话容器能起、能聊，
但一改配置就 500（容器一删数据也没了）。

不带 `DATABASE_URL` 时，对话本身可用，但**凡是落库的功能（话题列表、会话历史、知识库、检索）
都会 500** —— 没有数据库时这些表根本不存在。需要它们就把库接上：

```bash
docker run -d --name lab -p 8000:8000 -v llm-data:/app/data \
  -e API_TOKEN=换口令 -e DATABASE_URL=postgresql+psycopg://llm:llm_dev_pw@<pg 主机>:5432/llm \
  llm-app-lab:local
```

容器启动时会自己把库迁移到 head（和 `lab serve` 用的是同一个函数，幂等，最多重试 10 次等 pg 就绪）；
不想让它自动迁移就 `-e SKIP_MIGRATIONS=1`，自己跑编排。

`scripts/docker_smoke.sh` 把上面这些一键复核：起容器 → 双入口 → 前端产物 → 鉴权 → 写配置 → 重启后还在；
加 `WITH_DB=1` 会另起一个 pgvector，再验「入口脚本自动迁移 + 会话接口 200」这条路径。

### 装 wheel

```bash
pip install lab-0.4.0-py3-none-any.whl   # 或 uv pip install
lab init && lab serve
```

装好的包里带着前端产物和部署资产，不需要再 clone 仓库。数据目录按平台走，不是当前目录：

| 场景 | 数据目录与 `.env` |
| --- | --- |
| Linux | `~/.local/share/llm-app-lab` |
| macOS | `~/Library/Application Support/llm-app-lab` |
| Windows | `%LOCALAPPDATA%\llm-app-lab` |
| 源码检出 | 仓库里的 `data/` 和仓库根的 `.env` |

`LAB_DATA_DIR=<目录>` 整体搬走数据目录（`.env` 跟着走），`LAB_ENV_FILE=<文件>` 只换配置文件。

### 只是调接口

```bash
curl -N --noproxy '*' http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"用一句话介绍你自己"}],"stream":true}'
```

`-N` 关掉 curl 的缓冲，不然看不到逐块输出。

## 功能

**对话**：OpenAI 兼容的 `/v1/chat/completions`，流式（SSE）与非流式都有。请求独立携带消息历史。聊天页通过独立的会话接口保存和还原历史，使用 PostgreSQL。

**网关**：多 deployment 的路由与降级、两档超时（建连 / 读）、并发闸门、指数退避重试、熔断器、成本账本、Prometheus 指标。指标和账本都是手写的，没有引 Prometheus client，也没有引定价库。

**知识库**：上传 PDF / Word / PPT / 图片，解析 → 清洗 → 切片 → 向量化 → 入 pgvector。表格整块不切，标题路径写进 `chunks.section`，页眉页脚去掉，硬换行合并。

**检索**：`vector`（pgvector 余弦）/ `bm25`（CJK bigram 分词）/ `hybrid`（RRF 融合，默认）三种模式，可选 `qwen3-rerank` 精排。每条命中都带 `vector_rank` / `lexical_rank` / `matched_by` / `rerank_score`，能看出来它是被哪一路召回的、精排又把它挪了几位。

**问答**：`/v1/ask` 检索 → 收拢到最相关文档 → 精排 → 生成。强制引用（模型只能在正文里写 `[n]`，引用卡片由后端按编号生成）、低置信直接拒答（不调模型，零 token）、多轮指代改写。响应把 `abstained` / `citations` / `invalid_citations` / `uncited` 四个字段分开，答没答、依据是什么、答得干不干净是四件事。

命中散在多篇文档里时，模型容易拒答或把不相干的段落拼在一起：问答只保留分数最高的几篇文档、每篇最佳命中附近的连续切片（`RAG_FOCUS_DOCS` / `RAG_FOCUS_CHUNKS`）。

**网页搜索**：对话档输入框旁边有个地球开关，打开后先让模型判断这一轮要不要联网：消息里带链接且问的是这个链接，就抓正文（`action=fetch`）；需要最新外部信息才搜关键词；能直接回答就不联网、不发搜索块。模型觉得摘要不够时可以接着再搜、或挑搜索结果读正文（最多 `WEB_SEARCH_MAX_STEPS` 次，其中读正文最多 `WEB_SEARCH_MAX_FETCHES` 次；两篇都得看时一次并行读两条），每一轮都在正文上方显示成一个可折叠块（会随会话落库，切换会话或刷新后仍在），读取块标出正文字数与是否被截断。联网结果作为 system 上下文再让模型回答，引用写成来源名称或链接，不在正文里输出 `[1]` 这类编号。网页内容按不可信数据处理：提示词明确要求忽略正文里的指令，防 Prompt Injection。搜索引擎用自托管的 SearXNG，结果条数 `WEB_SEARCH_LIMIT`（默认 8）。任务档把它拆成两个读工具：`web_search` 查关键词、`web_fetch` 抓指定 URL 的正文（HTML 走 trafilatura 提正文，PDF 走 pymupdf），`web_fetch` 默认免审批、只允许 http/https 且逐跳检查解析出的 IP（内网和环回地址在预检中拒绝，连接层的出口边界见维护记录）。搜索失败不阻断回答：帧里带 `error`，模型照常答。没配 `WEB_SEARCH_BASE_URL` 时开关置灰、请求返回 409 `web_search_unavailable`。

本地起法：`docker compose up -d` 一个 `searxng/searxng`，`settings.yml` 里开 `search.formats: [html, json]`，并在 `outgoing.proxies` 指向宿主代理（容器里写 `http://host.docker.internal:7897`）——不配代理时境外引擎全被 403/超时，搜索会返回空。给容器加 healthcheck 定时空查询预热，否则冷启动第一次搜索要等引擎初始化几秒。`web_fetch` 同样走系统代理（`https_proxy`），本机直连境外站点常被拖到 20s 以上；搜索引擎结果页（`/search?q=`）会被直接拒绝，不让模型抓一页没正文的结果页浪费时间。

**Agent**：`/v1/agent/chat` 走「决策轮非流式 + 总结轮流式」的循环。内置三个工具（计算、网关统计、记待办），配上知识库之后按需多注册两个（检索片段、取同页上下文），配了工作目录之后再多八个（列目录、读文件、按文件名搜、**按内容搜**、写、改、删，以及在沙箱里跑代码的 `run_code`）。

`run_code` 让模型能进入「写 → 跑 → 读报错 → 改 → 再跑」的闭环：它把代码交给 `sandbox.py`，那里按「bubblewrap → Landlock → 不可用则拒绝」的顺序降级，两层都做写隔离并且默认断网（bwrap 用挂载命名空间，Landlock 用 `unshare -Urn`；断网要是不成，整次调用照样拒绝），rlimit 兜住 CPU 与内存，输出按「头 200 行 + 尾 100 行」裁剪（traceback 在尾部）。**两层全都没有时它拒绝执行，绝不悄悄退回「就在工作目录里直接跑」** —— 一次静默降级会让「有沙箱」这个前提从此不可信。`data` 里的 `sandbox` 字段记录这一轮实际用了哪一层。

循环只有**一套**护栏（一问一答的对话走的是另一条路 `/v1/chat/completions`，压根不进这个循环）：

| 步数 | token 预算 | 同参重复 | 上下文压缩 |
| --- | --- | --- | --- |
| **不限** | 100 万 | 4 次 | 每步前按实测 token 主动压 |

不限步是故意的：一个有意义的编码任务经常是「读 → 改 → 跑 → 看报错 → 再改」，六步刚够跑一轮，第十二步往往正好卡在改完还没验证的位置 —— 那种中断比不给工具更气人。真正的刹车是 100 万 token：它按「跑飞了拉闸」设计，不是「一个任务该花多少」。

**上下文压缩**（`src/lab/agent/compaction.py`）是无限步能成立的前提 —— 历史每一步都要重发，只放开步数的话十几步之后就撑爆窗口。做法是把历史按「一条 assistant + 它引发的所有 tool 结果」切成单元（这个边界是消息序列里唯一合法的裁剪点，单独裁掉 tool 结果会让上游 400），把最旧的若干个单元交给模型摘要成一段，再用 `role=user` 注入回去，尾部保留最近 3 个单元的原文。两条触发路径：上一步实测 `usage.prompt_tokens` 越过 4.8 万时主动压；上游报超窗时被动压一次再重试同一步。压缩失败不中断任务 —— 往历史里追加一句「上下文压缩失败了，请尽量简短作答」然后继续，比直接抛错更接近用户想要的。每次压缩单独发一帧 `context_compacted`，所以界面上能看见「这里压过一次」，不会莫名其妙地丢失细节。压缩次数有上限（默认 24 次，请求体 `max_compactions` 可改，1–64）：它既是「压完还是超 → 再压 → 还是超」这道病态循环的刹车，也得容得下**一整个合法任务** —— 每压一次触发计数就归零，一次百万 token 的任务大约要压 21 次，上限比 21 小就等于让长任务死在最后一公里。

**对话档**（`/v1/chat/completions`）不进这个循环，它按另一套阈值：估算整段历史越过 256k token 就先压一轮再发。它没有服务端历史、拿不到上游亲口的实测值，所以用估算器。偏差不是「±15% 那么窄的一条带子」：拿真上游的 `usage.prompt_tokens` 标定下来，纯散文会被高估 1.3–1.4 倍（安全方向），而代码和 JSON 曾被低估到 0.70x / 0.58x（危险方向，工具返回的正是这两种形态）。所以上下文那条路用另一组费率 —— ASCII 标点半个 token、数字两字符一个 —— 与 RAG 切片共用同一个函数但传不同参数：切片那边的 `chunk_size=400` 与已入库的向量绑在一起，挪一个字符就要重灌全库。标定后最差一类从 0.58x 抬到 0.95x。估低了不致命 —— 请求照发、上游报超窗、走被动压缩那条兜底路；估高了只是多花一次摘要调用。两处图省事的做法都要避免：把阈值定得极低（每轮都白花一次调用）、或者干脆不算（长对话每次都要先吃一个 400 才转弯）。

SSE 里逐帧推工具轨迹，前端渲染成可折叠的步骤。

后台运行独立于 SSE 连接。短暂断开可用 `X-Run-Id` 和 `Last-Event-ID` 补读仍保留的事件。容量满时先清理最早完成的运行，64 个名额均由活动任务占用时，新的任务请求收到 HTTP 503。知识库工具在查库时自行打开会话，查完即归还连接。

**写操作审批**：带 `needs_approval` 的工具在真正执行前挂起，发一帧审批请求，等人在浏览器上点「允许一次」。120 秒没人理按「已取消」处理，不是按「允许」。

**调度**：当前接口支持任务登记、按计划触发和状态记录。应用还未接入模型执行器。

**MCP**：把 MCP 服务器接进 Agent，stdio 和 Streamable HTTP 两种传输，服务器暴露的工具自动以 `mcp__{服务器}__{工具}` 进工具列表。

**模型提供商**：模型**只**来自这里 —— 运行期在设置页登记任意 OpenAI Chat Completions 兼容的网关（自建 vLLM / Ollama / 厂商兼容层，或 one-api / new-api 这类中转站），也支持 **Anthropic Messages** 协议（Claude 官方 API 及其兼容网关：地址填到域名或 `/v1` 为止，鉴权走 `x-api-key` + `anthropic-version`，工具调用、流式与用量统计都已适配），地址 + 密钥 + 模型清单写进数据目录的 `providers.json`，下一个请求就生效。默认模型 = 文件里第一个 provider 的第一个模型。模型名必须写成 `provider id / 上游模型名`（裸名返回 422，不猜前缀）；一个都没配时服务正常启动，聊天接口返回 409 并把界面引到设置页。密钥存在服务端、只写不读，接口只回末四位。

**余额查询**（W13，可选）：给某个 provider 配上余额接口后，每次模型调用前后各读一次余额，用差值估算这次花了多少。快照落数据目录的 `data/balance.sqlite3`，使用量页显示「余额 / 近 N 小时花费」，设置页的 provider 行上点「余额」可现查一次。三种预设：`openai-billing`（one-api / new-api 类中转站：额度减已用）、`deepseek`（官方 `/user/balance`）、`custom`（自己填地址 + JSON 点路径 + 换算比例；以 `/` 开头的地址拼在 provider 的 API 地址后面）。单位只标 `usd` / `cny`，**不换算汇率**。查询失败静默降级（不影响聊天），页面加载时也不会去轮询别人的账单服务 —— 只有请求路径上的采样和手动点的那一下会打外部接口。快照保留 30 天，每 200 次写入顺带清一次过期行（不放在每次写入里，是为了别让并发请求在写锁上排队）。

**价格表**（W13.1）：`src/lab/data/pricing.json` 记公开单价（每百万 token，USD），决定「这次花了多少钱」和界面上那个数是不是可信。查价先按 `provider/model` **全名**精确匹配，查不到再退到**裸模型名** —— provider id 是用户自己起的（`acme`、`commandcode`），同一个模型换个 id 不该让价格全丢；回退只剥一层 `/` 前缀、不做模糊匹配，全名命中永远优先（不同网关对同名模型收不同价时，写一条全名就覆盖）。当前收录 `deepseek/deepseek-flash` 加四条裸模型名（`claude-sonnet-4-5` / `claude-haiku-4-5` / `claude-opus-4-1` / `gpt-4o-mini`，公开牌价、采集于 2025-11，**可能已经变动**，条目里带 `price_source` 说明来源）。没收录的模型不编价格：`GET /v1/models` 标 `priced=false`，账本每条记录带 `cost_source`（`price_table` / `none`），「按模型」和「最近调用」两张表因此口径一致，都写「未收录价格」而不是 `$0.000000`。

单次差值是**近似**的：余额 100 时 A、B 同时开始（两个 before 都读到 100），结束后 A 记 10、B 记 20，加起来 30，实际只花了 20。所以逐请求值标 `≈`，而「近 N 小时」用窗口首尾差，把并发合计进去才是准的；窗口内充过值时首尾差为负，界面显示「窗口内充值过」而不是负花费。

**对话界面（MustBknown）**：React 19 + Vite + Tailwind 4 + shadcn，构建产物挂在 `/app/`。五个页面：对话、知识库、检索、问答、运行状态；模型提供商、向量与精排、MCP 服务器、使用量与账单、网关管理台入口全在设置弹窗里。对话页可以把推理模型的「思考」显示成可折叠块，也能彻底关掉（请求里带 `thinking: {"type":"disabled"}`，只对认这个字段的上游生效）；任务页把每一步的思考夹在工具调用之间，不计步数。可选 Token 鉴权，`API_TOKEN` 留空就完全不校验。

**网关管理台**：第二个独立前端入口，构建产物挂在 `/console/`（`web/console.html` + `vite.console.config.ts` → `web/dist-console`，与对话界面同一套 Vite，只是入口、base 与端口不同）。七个页面：仪表盘、渠道、模型、日志、账单、审计、系统。渠道页能新建 / 编辑 / 删除（删除与密钥覆盖都要二次确认）、查余额、测连通性、拉模型列表，所有写操作都落一条 `config.change` 审计；调用日志读的是落盘历史（`data/usage.sqlite3`，保留 30 天），不是进程内那圈环形缓冲。版式借 new-api 的「平铺页面 + 块自带边框」，视觉真源仍是 `web/DESIGN.md`。

## 架构

维护记录与上游参考见 [2026-12-04 工程审查](MAINTENANCE.md)。

```
浏览器 / curl
     │
     ▼
FastAPI (uvicorn, 单 worker)
     │
     ├── /v1/chat/completions ──► LLMClient ──► FallbackChain ──► Provider
     │                              │           (熔断 + 冷却)
     │                              └──► 重试 / 两档超时 / 并发闸门 / 成本 / 指标
     │
     ├── /v1/search, /v1/ask ───► RAG 侧 ──► pgvector + BM25 + RRF + rerank + 生成
     │
     ├── /v1/agent/chat ────────► Agent 循环 ──► 工具注册表 ──► 内置工具 / 文件工具 / MCP
     │                              └──► 审批登记处（进程内 Future）
     │
     └── /admin/* ──────────────► 用量 / 熔断 / 提供商 / 工作目录 / MCP 配置
```

数据库是 Postgres + pgvector，七张表：`documents` / `chunks` / `chunk_terms`（BM25 倒排）/ `conversations`（问答轮次）/ `chat_conversations` / `chat_messages`（对话落库）/ `usage_events`（预留）。迁移走 Alembic，五个版本。

配置全在 `.env`，由 pydantic-settings 读进一个 `Settings`。运行期会变的东西（模型提供商、工作目录、MCP 服务器）不进 `.env`，分别落在数据目录的 `providers.json` / `settings.json` / `mcp-servers.json`，改完下一个请求就生效，不用重启。

## 目录

```
src/lab/
├── __init__.py          # lab 命令入口（serve / init / doctor）
├── paths.py             # 唯一的路径来源：数据目录、前端产物、部署资产、.env
├── cli.py               # llm-cli 命令行
├── workspace.py         # 工作目录的读写与三态判断
├── native_dialog.py     # 弹系统原生「选文件夹」框
├── app/                 # serve / init / doctor / docker / migrations / output
├── agent/               # tools（注册表 + 内置工具）/ file_tools / loop / approval
├── mcp/                 # config / client（两种传输）/ manager
├── chat/store.py        # 对话落库
├── eval/                # 评测集读取、检索指标、生成指标、judge、runner
├── core/                # config / errors / logging / cost / retry / router
│                        # resilience / metrics / usage / client
├── db/                  # base / models / session
├── rag/                 # types / parsing / cleaning / structure / chunking
│                        # embedding / indexing / search / upload
│                        # lexical / hybrid / rerank / answer / conversation / rewrite
├── providers/           # base / openai_compat / anthropic / mock / registry / store / custom
└── api/                 # main / auth / middleware / errors / sse / deps
                         # chat_routes / rag_routes / ask_routes / agent_routes
                         # provider_routes / mcp_routes / settings_routes

web/                     # React 控制台，构建产物挂到 /app/
├── DESIGN.md            # 视觉约定：容器与宽度、字号、颜色 token、组件映射
└── src/
    ├── lib/             # api.ts（端点 + SSE 解析 + 错误归一）/ app-state.ts / tabs.ts
    ├── components/      # 侧栏 / 顶栏 / 窄屏底部 tab / 用户菜单 / 三态 / ui（23 个基件）
    └── features/        # chat / knowledge / ops / rag / settings
```

## 几个值得说的取舍

**为什么网关层全是手写 ASGI 中间件。** 指标、请求 ID、访问日志三件事都需要在「请求进来但还没进路由」的时候做，而且必须能拿到路由模板（`/v1/documents/{id}` 而不是 `/v1/documents/abc`），否则指标会按 id 爆炸。写成纯 ASGI 中间件而不是 `BaseHTTPMiddleware`，是因为后者会包一层 anyio task group，SSE 长连接在这种包装下容易出「客户端断开后生成器还在写」的问题。

**为什么成本账本和指标不引库。** 需求只有四个计数器加一个直方图，而 Prometheus client 会带来一套自己的注册表和线程模型。手写就是个字符串拼接，十二档延迟桶手动维护，代价可控。

**为什么未知模型不报错、点名失败才报错。** 第三方模型必然不在本地价格表里，原来对未知模型抛 `ConfigError` 会让新登记的第一个请求直接 502。现在 `try_estimate_cost()` 返回 `(0.0, False)`，`GET /v1/models` 里标 `priced=false`，账本里能看出「这条没被计价」而不是编一个价格。但**带 `/` 且不在已知 deployment 里的模型名一律 422 `unknown_model`** —— 这条是真的踩过坑：早期 `FallbackChain._ordered()` 匹配不上就返回全部 deployment，于是删掉一个 provider 之后，请求静默打到了 `.env` 里的默认上游，HTTP 200、内容正常、账记在别人的 key 上。带 `/` 就是显式点名，匹配不上必须报错。

**为什么价格表要能退到裸模型名。** 价格是模型的属性，不是 provider 的属性：同一个 `claude-sonnet-4-5` 走官方、走 one-api、走你自起的 `my-relay`，单价是同一份公开牌价。如果只按 `provider/model` 全名查，用户每加一个网关就要把整张表抄一遍，改个 id 价格就全归零，界面上满屏「未收录价格」——那种「不知道」是配置造成的假象。所以查价按全名 → 裸名两级退，全名永远优先（个别网关加价时写一条全名覆盖它）。代价是「裸名条目」是一种全局默认值：两家网关对同名模型确实收不同价时，不写全名的那家会按默认价记账，这一点只能靠文档说清楚。

**切换 embedding 模型。** 在设置里更换 embedding provider 或模型后，可用「重建索引」为已有切片重算向量。向量查询和索引复用都按文档记录的 provider、模型和维度匹配。混合检索仍能通过 BM25 找到尚未重建的文档。更早的文档缺少向量来源时，同样适用。若此前在模型切换后导入过文档，建议重建一次，以修复历史上可能复用并误标的向量。重建保留原文、切片和页码。

**为什么 `GET /v1/index-info` 存在。** `EMBEDDING_PROVIDER=local` 时真正干活的是 `LOCAL_EMBEDDING_MODEL`，而 `EMBEDDING_MODEL` 还是 DashScope 的默认值，照着配置回显会让界面长期显示一个从来没被调用过的模型名。修法不是打补丁，是把真名变成协议的一部分：`Embedder` 协议带 `model` 和 `provider` 两个属性，三个实现各自返回自己的。

**为什么文件工具要用六道防线。** 文件工具的威胁模型是「模型给出的**路径**」，不是「恶意程序」：`../../etc/passwd`、指向目录外的符号链接、把 `/dev/zero` 当普通文件读。所以路径先 `resolve()` 再判 `is_relative_to(root)`（字符串前缀匹配会被 `../` 绕过，而且 `/tmp/work` 和 `/tmp/work2` 前缀相同）；符号链接先看原始路径再看解析结果；`stat.S_ISREG()` 挡设备文件；单文件超过 1 MB 直接拒绝而不是截断（截断会让模型以为读完了）；读超 2000 行明确写「还有 N 行未显示」；非 UTF-8 强制 `errors="replace"` 并在正文里标注替换过。

**`search_content` 没有新增防线，只是多了一个「慢」需要考虑。** 它复用同一套 `resolve_in_root` 与 `O_NOFOLLOW`，所以路径相关的边界一条没松；但遍历整个工作目录可能跑很久，而它跑在共享默认线程池（`min(32, cpu+4)`）里 —— `asyncio.wait_for` 只能放弃等待、停不掉线程。所以每个工具的预算通过 `contextvars` 传到工作线程，遍历在循环里自己检查截止时刻，到点就带着「后面的文件没搜」返回。做不到强制杀死，就不假装做得到。

**但 `run_code` 换了一个威胁模型。** 上面那套防线挡的是「一个手滑的路径」，而 `run_code` 让模型交出的是**代码** —— 它可以 `os.chdir("/")`、可以开十个线程、可以 `while True`。同一个进程里没有任何路径判断能约束它，所以这一条路必须交给内核：bubblewrap 给最小根 + 私有 PID 命名空间 + 断网，Landlock 只留工作区可写。这两个都不可用时 `run_code` 直接拒绝执行，`kind` 是 `dangerous` 且恒需要审批 —— 一次点「允许」就是一次明确的授权，而不是一个默认。

**为什么写操作要审批。** `write_file` 覆盖时必须回传 `read_file` 给的 sha256 前 12 位。听起来像仪式，拦的是真实场景：模型读了文件 → 用户顺手改了一行 → 模型写回，改动被静默覆盖且事后无人知道。带上哈希之后，工具报错、模型重读、看到用户的新改动。`edit_file` 要求 `old_string` 唯一匹配，`delete_file` 只删文件不删目录（`shutil.rmtree` 误删范围太大），也不自动 `mkdir -p` 父目录。

**为什么必须单 worker。** 审批的待审表就是进程内的 `dict[str, asyncio.Future]`。SSE 流和「点允许」那个 POST 能对上，是因为它们在同一个事件循环里。多 worker 时两者可能落在不同进程，Future 不在一个地址空间，审批永远等不到答复，直到 120 秒超时被记成「已取消」。所以 `lab serve` 显式钉死 `workers=1`（不传的话 uvicorn 会去读 `WEB_CONCURRENCY`）、`lab doctor` 多一条「并发进程数」检查、审批 id 里带发起进程的 pid，跨进程答复直接回 409。如果你自己用 `uvicorn --workers 4` 启动，前两道管不到你，只有第三道会在点允许时给你一个明确的 409。

**为什么 MCP 服务器 id 不许带下划线。** 工具名是 `mcp__{id}__{tool}`，id 里没有下划线，「第一个 `__` 就是 id 的结尾」才永远成立。否则 `(id="a__b", tool="c")` 和 `(id="a", tool="b__c")` 会拼出同一个名字。

## HTTP 接口

`/healthz` 和 `/metrics` 永远匿名可达（容器健康检查和 Prometheus 抓取依赖这一点），配了 `API_TOKEN` 时只有 `/v1/*` 和 `/admin/*` 需要 `X-API-Token`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/healthz` | 存活与版本 |
| GET | `/metrics` | Prometheus 文本格式 |
| POST | `/v1/chat/completions` | OpenAI 兼容，`stream` 决定流式或非流式 |
| POST | `/v1/extract` | 结构化抽取，给 JSON Schema 拿校验过的对象 |
| GET | `/v1/models` | 内置与自定义两边的模型目录 |
| POST | `/v1/documents` | 上传入库（新建 201，内容重复 200 且 `created=false`） |
| GET | `/v1/documents` | 文档列表 |
| DELETE | `/v1/documents/{id}` | 删文档（切片级联） |
| GET | `/v1/search` | `q` / `top_k` / `mode` / `rerank` / `rrf_k` |
| POST | `/v1/ask` | 检索 + 精排 + 生成，带引用与拒答 |
| GET | `/v1/index-info` | 真正被调用的 embedding / rerank 模型名 |
| POST | `/v1/agent/chat` | 带工具调用的对话，SSE 工具轨迹帧 |
| POST | `/v1/agent/approvals/{id}` | 提交审批决定，只能 `allowed-once` / `rejected` |
| GET/PUT/PATCH/DELETE | `/v1/chat/conversations[/{id}]` | 会话落库，五个接口 |
| GET | `/admin/usage` | 累计 token / 成本 / by_model / 最近 1000 次 |
| GET | `/admin/resilience` | 熔断器状态 / 并发占用 / 两档超时 |
| GET/POST/PATCH/DELETE | `/admin/providers[/{id}]` | 自定义提供商，密钥只写不读 |
| PUT | `/admin/providers/order` | 调整渠道展示顺序（数组顺序即顺序） |
| POST | `/admin/providers/{id}/models:discover` | 让服务端去问上游要模型目录 |
| GET/PUT/DELETE | `/admin/settings[/working-directory]` | 工作目录 |
| POST | `/admin/settings/working-directory/pick` | 弹系统原生选择框 |
| GET/POST/PATCH/DELETE | `/admin/mcp-servers[/{id}]` | MCP 服务器 |
| POST | `/admin/mcp-servers/{id}/probe` | 真连一次，报回发现的工具名 |
| GET | `/admin/audit` | 审计记录，按 `action` / `outcome` / `target` / `before_id` 筛 |
| GET | `/admin/audit/stats` | 按动作计数，外加动作与结局的闭集 |

错误响应统一带 `request_id`，`error.code` 区分得比较细（配置错 500、上游出错 502、上游超时 504、限流 429、并发满 503、资源不存在 404、冲突 409、请求体问题 422），`/docs` 里有完整的 openapi。

## 审计

工具调用、审批、配置变更、知识库增删都会往 `数据目录/audit.sqlite3` 写一条记录。
六种动作：`tool.call`、`approval.request`、`approval.decide`、`config.change`、
`document.change`、`sandbox.run`；三种结局：`ok`、`denied`（规则说不）、`failed`
（试了但坏了）—— 最后两个必须分开，运维对它们的反应完全不同。

```bash
lab audit                          # 最新的在前
lab audit --action sandbox.run     # 这台机器上真跑过什么代码
lab audit --outcome denied --limit 100
lab audit --target notes.md        # 动过哪些带这个名字的东西
lab audit-stats                    # 按动作计数
```

**为什么不是数据库表。** 三条：①`lab.agent` 现在完全不碰 DB，审计点却全在 agent
层（工具与审批都在那儿），塞进 Postgres 要么让 agent 反向依赖 `lab.db`，要么让
`/v1/agent/chat` 多注入一个 `AsyncSession` 只为了记一行；②`lab serve --no-db` 是
文档写明的纯聊天模式，依赖 Postgres 会让这个模式的审计**完全**丢失 —— 而那个模式
恰恰是威胁模型最需要审计的场合（它能动的只有你的磁盘文件）；③审计写入绝不能失败
到影响主流程，SQLite 单文件失败面比"连不上数据库群"小得多。

**为什么单独一个文件，不塞 `data/settings.json`。** 那个文件是"当前值"语义的配置：
整份读写、用户可手改。审计是追加流、只增不改、几十万行。塞进去的后果是每记一条就
重写整份配置，而且手改配置会把审计历史覆盖掉。

**审计里没有文件正文。** 每条记录的 `target` 只取**定位用**的参数
（`path` / `pattern` / `expression` / `url` / `server_id` 这类白名单），`detail`
成功时为空、失败时是错误信息。刻意不存 `write_file` 的 `content`、`run_code` 的
`code`、`edit_file` 的 `new_string` —— 一个能重建你文件内容的审计库，本身就是一份
不该存在的副本。同理 `approval.request` 记的是「第 1 步要执行 write_file，等用户
答复」而不是当时的完整参数。

**写入用的是 `instr` 不是 `LIKE`。** 搜 `_` 或 `%` 时 `LIKE` 会当通配符，用户搜带
下划线的文件名会静默多命中；`query(target_contains=...)` 用 `instr` 才是真的子串。

## 配置

全部在 `.env`，`.env.example` 里有逐行注释。主要分四块：

**模型与凭据**：不在 `.env` 里（W12 起）。模型在运行期由设置页写进数据目录的 `providers.json`；`.env` 里残留的 `LLM_*` 会被静默忽略，`lab doctor` 会提示「已不再生效」。

**网关**：`TIMEOUT_S`、`CONNECT_TIMEOUT_S`、`READ_TIMEOUT_S`（不填回退到 `TIMEOUT_S`）、`MAX_CONCURRENCY`、`QUEUE_TIMEOUT_S`。

**RAG**：`DATABASE_URL`、embedding 三选一（`api` = DashScope、`local` = LM Studio、`hash` = 确定性假向量只用于离线测试）、`CHUNK_SIZE` / `CHUNK_OVERLAP`、`RERANK_ENABLED`、`ANSWER_DISTANCE_THRESHOLD`（低置信拒答线，默认 0.55）、`RAG_FOCUS_DOCS` / `RAG_FOCUS_CHUNKS`（问答保留的文档数与切片数）、`CONVERSATION_HISTORY_TURNS`、`REWRITE_ENABLED`。

**网页搜索**：`WEB_SEARCH_BASE_URL`（SearXNG 地址；留空即关闭）、`WEB_SEARCH_DECIDE`（默认 true，先由模型判断要不要联网）、`WEB_SEARCH_LIMIT`、`WEB_SEARCH_LANGUAGE`、`WEB_SEARCH_MAX_STEPS`（一轮最多联网几次，默认 10）、`WEB_SEARCH_MAX_FETCHES`（一轮最多读几个链接，默认 2）、`WEB_SEARCH_TIMEOUT_S`、`WEB_FETCH_TIMEOUT_S`、`WEB_FETCH_MAX_BYTES`、`WEB_FETCH_MAX_CHARS`。搜索返回后会先按查询词命中度重排、丢弃没有主机名的坏链接、同站点最多保留 2 条。

**界面**：`API_TOKEN`（留空不校验）、`LAB_DATA_DIR`、`WEB_DIST`。

`.env` 里绝对不能出现 `LAB_DATA_DIR` —— 它决定数据目录在哪，不能反过来由数据目录里的文件决定。

## 测试

```bash
uv run pytest                       # 2409 passed / 2 skipped（unit 1957 / api 432 / integration 20）
uv run pytest --cov -q              # 带覆盖率，低于 60% 直接失败
bash scripts/check.sh               # ruff check + ruff format --check + mypy + pytest --cov
```

覆盖率现在 95.08%（`src/lab` 10554 语句 / 519 未覆盖）。门禁定 60 是防倒退的棘轮，不是质量刻度 —— 定 90 会逼出大量只调一行 getter 的假测试。

测试按层分目录：`tests/unit` 不碰 HTTP，`tests/api` 用 TestClient，`tests/integration` 走真实 httpx 传输层加 respx。HTTP 语义（超时映射、429/5xx 重试次数、SSE `[DONE]`、坏 JSON 修复）由 `tests/integration/test_http_semantics.py` 覆盖，断言的是真正发出去的请求体，不是 mock 收到了什么。

前端只有静态检查，没有单元测试：

```bash
cd web && pnpm exec tsc -b          # 严格模式类型检查
cd web && pnpm exec oxlint          # 当前 4 条 warning：3 条在第三方组件（badge/button/sidebar）、1 条在 use-mobile
cd web && VITE_BASE=/app/ pnpm build
```

死代码复核：`python3 scripts/deadcode_audit.py`。它从两个真实入口（`web/src/main.tsx`、`web/src/console/main.tsx`）做可达性遍历，列出所有没人走得到的文件 —— W12 删掉 64 个 / 8,049 行之后，现在跑出来是 125 个源文件、0 个死文件。另附「只被 1 处引用」与「computed 动态 import」两栏供人工确认；它是一份报告、不是门禁（`--json` 给机器读，退出码永远是 0）。

### CI

四个 job：`check`（ruff + format + mypy + pytest --cov）、`docker`（干净机器上构建并打印镜像大小）、`alembic + pgvector roundtrip`（起 pg16 service，跑迁移和 `scripts/db_smoke.sh`）、`wheel`（构建前端 → 打包 → 干净 venv 装 → 起服务 → 断言 `/app/` 和静态资源都 200）。

`wheel` job 的核心不是「构建成功」而是「装出来能用」。`uv build` 在源码树里跑永远有全部文件，漏打包根本不报错，所以它必须在干净 venv 里做非 editable 安装，然后真的发 HTTP 请求要 `/app/` 拿到 200。

真实冒烟（`scripts/smoke_w3.sh`，需要真 key）只在本机跑，不进 CI。代价是 CI 覆盖不到真实上游链路。

## 打包与分发

```bash
bash scripts/build_wheel.sh          # 构建前端 → 拷产物进包 → uv build → 校验文件集合
bash scripts/build_release.sh        # 上面那套 + 打一个能发给别人直接跑的 zip
```

`build_release.sh` 产出的 `dist/llm-app-lab-<版本>.zip` 里是一个 `llm-app-lab-<版本>/` 目录，装着 wheel、`start.sh`、`start.ps1` 和这份 README。拿到 zip 的人解压后 `bash start.sh`（Windows 是 `.\start.ps1`）就装好并起服务。

两个容易漏的细节：zip 条目必须只有一层顶层目录，不然解压到下载文件夹就是一堆散文件；`start.sh` 必须带可执行位（zip 能存 Unix 权限，但 Python 的 `zipfile` 默认不写，漏了就 `./start.sh` Permission denied，而 `bash start.sh` 又能跑）。

打包会往 `src/lab/web_dist/` 和 `src/lab/deploy/` 拷中间产物（都 gitignore 了）。`build_release.sh` 默认跑完就清掉，`--keep` 保留。

镜像 485 MiB（本机 `docker image inspect` 未压缩口径；CI runner 用 containerd，报的是压缩后的 109 MiB）。前端在单独的 stage 构建，运行时只拷 `dist`，node 不进运行镜像。

## 评测

120 条人工标注的评测集（事实 40 / 多跳 30 / 表格 25 / 无答案 25），检索和生成分开测。

| 指标 | 值 | 口径 |
| --- | --- | --- |
| Recall@5 | 0.9421 | 120 条题、95 条可答、gold 是人工标注的真实 chunk_id |
| MRR | 0.8794 | 第一名命中 gold 的平均倒数排名 |
| Faithfulness | 0.9890 | 90/91，含人工校准修正 |
| Abstain accuracy | 0.9583 | 115/120，口径 = 后端拒答 或 无引用 或 正文自陈无依据 |
| 精排代价 | +15.3pp 换 21 倍延迟 | Recall@5 0.7895 → 0.9421，14 ms → 296 ms |

```bash
uv run python scripts/eval_retrieval.py   # 四模式检索基线
uv run python scripts/eval_generation.py  # 生成四指标，约 580s
uv run python scripts/run_d4.py           # chunk_size × rerank × mode 共 12 组
```

三个口径细节：判官是自己写的 LLM-judge，`temperature=0` 加双评（不一致记 `conflict` 不进分子分母），抽 20 条人工校准一致 18 条，偏差方向是过严不是过松；换了 chunk_size 就必须重映射 gold，不重映射的症状是 R@1/R@5/MRR 精确等于 0.000 而不是「变差一点」；表格题做了 20 倍过采样（全库 1.5% 的表格切片占了评测集 20.8%），所以整体 Recall@5 只能读作这套分层样本上的召回。

badcase 逐条定性、八条已知局限、每组实验的原始数字都在 `eval/` 里（`report_*.md`、`experiments.json`、`gold_snapshot.json`），那批文件是评测工具链自己产出的，跟着代码走。

## 文档

| 文件 | 内容 |
| --- | --- |
| [`web/README.md`](web/README.md) | 前端：构建与开发、五个页面、技术选型与代价、质量与局限 |
| [`web/DESIGN.md`](web/DESIGN.md) | 视觉约定：容器与宽度、字号、颜色 token、组件映射、验收门槛 |
| [`eval/README.md`](eval/README.md) | 评测怎么做、指标怎么算、每份报告对应哪组实验 |

## 已知限制

- **审计只记到"动作 + 定位"，记不到"内容"**。查得到"谁在第 3 步改了 notes.md"，
  查不到"改成了什么"。这是刻意的取舍（见上面审计一节），但也意味着审计不能当
  版本控制用；真要回滚内容得靠 git 或备份。
- **审计库没有轮转和清理**。`audit.sqlite3` 会一直长，目前没有 `lab audit --vacuum`
  或按时间裁剪。用量大的部署需要自己加定期任务（`DELETE FROM audit_events WHERE at < ?`
  + `VACUUM`）。

- **单 worker**。多 worker 下审批链路会断，见上文。真要并发靠 asyncio。
- **工具结果不落盘**。进模型上下文的那一份是全文（`build_tool_message` 不截断），只有 SSE 帧截到 2000 字、落库的观测截到 500 字 —— 所以超长结果会把预算吃满，而不是让模型看到半截。
- **上下文压缩是摘要式的，会丢细节**。任务档在历史过长时把早期步骤摘要成一段（保留用户要求、已确认的事实与文件名、做过什么改动、试过不行的做法、未解决的事），原始消息就被移除了。所以「三十步之前那个报错的完整栈」是查不回来的，要它就得让模型当时把关键行记在回答里。摘要本身也是一次模型调用，会出现在账单上。
- **对话模式（`/v1/chat/completions`）的「无限」是三方配合的结果**：前端不再静默丢弃超过 40 条的历史，而是把已压缩过的前缀摘掉、只发剩下的（并把摘要带回来）；后端在估算值越过 256k 时先主动压一轮，压不动或估低了就等上游报超窗再压一次重试。缺任何一环，长对话都会表现成「它忘了前面说的」或者直接 502。另外 256k 是**政策**上限而不是保证：估算器按标定后的费率仍有 0.95x–1.43x 的偏差（代码/JSON 那侧取 0.95x，散文那侧 1.4x），而且压缩只能删轮次 —— 一条二十万字的粘贴是压不掉的。
- **`run_code` 的沙箱只管住 Linux**。bubblewrap 与 Landlock 都是 Linux 的内核设施；Windows / macOS 上一律判为「没有隔离层」，`run_code` 直接拒绝执行（macOS 明确不做）。文件工具仍然是纯路径判断，在任何平台都生效，但挡不住精心构造的路径 —— 工作目录里别放指向外部的软链。
- **`run_code` 需要审批，且审批超时 120 秒**。跑一段代码就是一次弹卡；一次「允许」只授权这一次调用。
- **MCP 工具列表只在连接时发现一次**，不支持 `tools/list_changed`，改了服务器的工具要重连。
- **`search_content` 是纯 Python 实现，不是真 grep**。它没有 `grep -C` 那样的上下文行、不读 `.gitignore`、只剪掉固定的十三个噪音目录（`.git` / `node_modules` / `.venv` 之类），单文件上限 5 MB、单行超 300 字截断、结果上限 500 处（默认 100）。用它定位、用 `read_file` 读上下文 —— 这是设计上的分工，不是能力欠缺。要真正的 rg 语义还是走 `run_code`（多一次审批）。- **`search_content` 会跳过工作目录里规模过大或读不了的文件，并把这些计数写在结果里**。「搜了 12 个文件没有匹配」和「只搜了 12 个里的 3 个」是两件不同的事，正文必须能区分，否则一个不完整的搜索会被当成事实。
- **待办清单是无状态的，不是数据库里的任务**。`todo_write` 每次收下整份清单（last-write-wins），校验后渲染成一句摘要喂回模型，同时把结构化的一份放进 `ToolResult.data`，经 SSE 帧与 `meta` 走到界面上那个常驻面板。它没有独立表、没有跨会话的"我的任务"，进程重启也不影响任何东西 —— 它只是**这一轮**推理的脚手架。清单跟着最后一条带清单的助手消息走，所以换一通对话就归零；同一条消息里的 20 项上限、200 字/项、同份清单里不许重名，都是为了让面板那一列始终读得下去。
- **审批超时固定 120 秒**，不可配。
- **前端没有单元测试**。

## License

未授权。私有项目。

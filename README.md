# llm-app-lab

一个仓库走完 W1–W8：`llm-cli`（命令行）→ FastAPI 服务（HTTP）→ `llm-gateway`（统一网关：重试 / 熔断 / 并发闸门 / 成本账本 / Prometheus 指标 / SSE 加固）→ RAG 数据侧（解析 → 清洗 → 切片 → 向量化 → 入库 → 检索）→ 混合检索与引用式问答 → 评测 → **React Web 控制台** → **Agent（工具调用 / 工作目录内读写文件 / MCP 服务器 / 写操作审批）** → **装成应用（wheel + 三命令 + Release 分发包）**。

**状态（W8：Agent 工具调用 + MCP + 变成能装的应用）**：**1925 个测试全绿 · 覆盖率 96% · CI 四个 job 绿**（`.github/workflows/ci.yml`：check / docker / alembic+pgvector roundtrip / **wheel 打包 + 装完 `/app/` 能开**） · **`pip install` 一个 wheel 就能用**：前端产物与 `compose.yaml`、`alembic/` 全部随包分发，`lab init` → `lab serve` 两条命令起完整应用 · **`lab doctor` 十二条检查**逐条报告根因与修复动作 · **路径锚点收敛**到 `src/lab/paths.py` 一处：检出跑用仓库目录，装好的包用平台数据目录 · `docker compose up -d --build` 一键起 app + postgres(pgvector) + redis · 镜像 485.1 MiB（前端构建在 builder stage，运行时只拷贝 `dist`） · 21 份真实文档（PDF 11 / Word 5 / PPT 5，633 页）→ 1587 个切片、0 空向量 · 检索：`vector / bm25 / hybrid` 三模式 + RRF(k=60) + `qwen3-rerank` 精排 · 问答：`POST /v1/ask` 强制引用 + 低置信拒答 + 多轮指代改写 · **前端两套 UI 并存**：`/` 是旧单页调试台（五 tab），`/app/` 是 React 控制台（对话 / 检索 / 问答 / 运行状态） · 可选鉴权：`API_TOKEN` 留空即不校验 · **可插拔模型提供商**：运行期登记第三方 OpenAI 兼容网关，`provider id` 即模型前缀，密钥只写不读 · **对话落库**：两张表 + 五个接口，刷新不丢、可回看历史话题 · **检索与问答显示真实模型名**：`GET /v1/index-info` 回显真正被调用的 embedding / rerank 模型 · **Agent 能动手了**（W7）：`/v1/agent/chat` 走「决策轮非流式 + 总结轮流式」的循环，5 个内置工具 + 工作目录内的 6 个文件工具；**写操作一律先问人**，审批卡挂在输入框上方，120 秒没人理就按「已取消」处理 · **MCP 服务器**（W8）：stdio 与 Streamable HTTP 两种传输，工具自动以 `mcp__{服务器}__{工具}` 进 Agent 的工具列表，配错会在 `lab doctor` 里连一遍真报 · **分发包**：`scripts/build_release.sh` 产出一个 zip，解压后 `start.sh` / `start.ps1` 一条命令装好并起服务

## 快速开始

两条路：**装成应用**（W8 起，推荐给使用者）和**从源码跑**（开发用）。

### 一、装成应用（W8 阶段 A）

```bash
pip install lab-0.2.0-py3-none-any.whl   # 或 uv pip install

lab init      # 建数据目录、写 .env 模板、升级数据库迁移
              # 然后按提示编辑 .env，填入 LLM_API_KEY
lab doctor    # 十二条检查，告诉你哪一步没配好、怎么修
lab serve     # 起服务并自动打开浏览器
```

`lab serve` 自己把 Postgres（Docker Compose）拉起来、跑迁移、找一个没被占用的端口、等服务真的在监听之后再开浏览器。Ctrl+C 一次干净退出：不残留进程、不留孤儿容器；**只停它自己这次拉起来的容器**，之前就在跑的不动。

数据落在一个目录里（不是当前目录，也不是仓库）：

| 场景 | 数据目录 | `.env` |
|---|---|---|
| 装好的包（Linux） | `~/.local/share/llm-app-lab` | 同左 |
| 装好的包（macOS） | `~/Library/Application Support/llm-app-lab` | 同左 |
| 装好的包（Windows） | `%LOCALAPPDATA%\llm-app-lab` | 同左 |
| 源码检出 | 仓库里的 `data/` | 仓库根的 `.env` |

三条命令共用的开关：`LAB_DATA_DIR=<目录>` 整体搬走数据目录（`.env` 跟着走），`LAB_ENV_FILE=<文件>` 只换配置文件。**`LAB_DATA_DIR` 只认真实环境变量，不读 `.env`** —— 它决定 `.env` 在哪，不能反过来由 `.env` 决定。

```bash
lab serve --help     # --host / --port / --no-browser / --no-db / --reload
lab init --help      # --data-dir / --no-migrate
lab doctor --help    # --port
```

### 二、从源码跑（开发）

```bash
uv sync
cp .env.example .env      # 填入 DeepSeek API key

# 命令行调用
uv run llm-cli chat "用一句话解释什么是幂等。"

# 带参数
uv run llm-cli chat "写个快排" --model deepseek/deepseek-flash --temperature 0.3 --max-tokens 200

# HTTP 服务（W2）
uv run uvicorn lab.api.main:app --host 0.0.0.0 --port 8000 --reload
# 浏览器打开 http://127.0.0.1:8000/      旧单页调试台（五 tab，原生 JS，不用构建）
#           http://127.0.0.1:8000/app/   React 控制台（需先构建，见「Web UI」一节）
# Swagger UI：http://127.0.0.1:8000/docs

# 等价于上面那一堆：检出里直接跑 CLI 三命令
uv run lab init && uv run lab serve
```

### 打包

```bash
bash scripts/build_wheel.sh          # 构建前端 → 拷产物进包 → uv build → 校验
bash scripts/build_wheel.sh --skip-web   # 前端已经构建过，省 30 秒

bash scripts/build_release.sh        # 上一行 + 打出一个能发给别人直接跑的 zip
```

五步：① `VITE_BASE=/app/ vite build` ② 前端产物拷进 `src/lab/web_dist/` ③ `compose.yaml` + `alembic/` 拷进 `src/lab/deploy/` ④ `uv build` ⑤ **用 `zipfile` / `tarfile` 打开产物，逐个比对文件集合**。第 ⑤ 步不是走过场：漏一个文件装出来就是 404 或白屏，而这在源码树里永远看不出来（源码树有全部文件）。

`build_release.sh` 在 wheel 之上多包一层：`dist/llm-app-lab-<版本>.zip` 里是一个 `llm-app-lab-<版本>/` 目录，装着 wheel、`start.sh`、`start.ps1` 和 README。拿到 zip 的人解压后 `bash start.sh`（Windows 是 `.\start.ps1`）就装好并起服务 —— 建 venv、装依赖、`lab init`、`lab serve` 全在里面。两个容易漏掉的细节：**zip 条目必须只有一层顶层目录**（不套一层，解压到下载文件夹就是一堆散文件），**`start.sh` 必须带可执行位**（zip 能存 Unix 权限，但 Python 的 `zipfile` 默认不写；漏了就 `./start.sh` Permission denied 而 `bash start.sh` 又能跑，只有一半人会撞上）。

打包脚本会往 `src/lab/web_dist/`、`src/lab/deploy/` 拷中间产物（都被 gitignore）。`build_release.sh` 默认跑完就清掉，`--keep` 保留；`build_wheel.sh` 不清，手工跑完要自己 `rm -rf` 这两个目录，否则 `git status` 会多出东西。

## 结构

```
src/lab/
├── __init__.py            # W8：`lab` 命令入口（serve / init / doctor，子命令按需 import）
├── paths.py               # W8：唯一的路径来源（数据目录 / 前端产物 / 部署资产 / .env）
├── app/                   # W8：把服务变成可安装的应用
│   ├── serve.py           # lab serve：拉数据库 → 跑迁移 → 找端口 → 起 uvicorn → 干净退出
│   ├── init.py            # lab init：建数据目录 + 写 .env 模板 + 升级迁移
│   ├── doctor.py          # lab doctor：十二条检查，只报根因 + 给修复动作
│   ├── docker.py          # Compose 的子进程封装（daemon 探测 / 容器状态 / 健康等待）
│   ├── migrations.py      # alembic 的读版本与升级（不构造完整 Settings）
│   └── output.py          # 终端输出（单色、不打 ANSI、错误走 stderr）
├── cli.py                 # llm-cli 命令行入口
├── workspace.py           # W8：工作目录（运行时设置，存 data/settings.json，不存 .env）
├── native_dialog.py       # W8：弹系统原生「选文件夹」对话框（浏览器拿不到绝对路径）
├── agent/                 # W7：工具调用循环
│   ├── tools.py           # 工具注册表 + 5 个内置工具 + 6 个文件工具的注册门槛
│   ├── file_tools.py      # 只能在指定目录里干活的文件工具（六道防线，见下文）
│   ├── loop.py            # Agent 循环：决策轮非流式 / 总结轮流式 + 三道护栏
│   └── approval.py        # 写操作审批：进程内的待审表 + 超时 + pid 归属
├── mcp/                   # W8：MCP 服务器
│   ├── config.py          # data/mcp-servers.json 的读写与校验（宁严不宽）
│   ├── client.py          # stdio / Streamable HTTP 两种传输
│   └── manager.py         # 一台服务器一条连接，工具名去重后并进工具列表
├── chat/
│   └── store.py           # W6.5 补 3：对话落库（全量覆盖保存 / 列表不读正文 / 删靠 CASCADE）
├── eval/                  # W6：评测
│   ├── dataset.py         # 120 条评测集的读取与口径
│   ├── coverage.py        # 检索侧：Recall@k / MRR
│   ├── generation.py      # 生成侧：Faithfulness / Abstain accuracy
│   ├── metrics.py         # 指标口径与聚合
│   ├── judge.py           # 自己写的 LLM-judge（双评 + 资料顺序随机化）
│   └── runner.py          # 三份报告的编排
├── core/
│   ├── config.py          # pydantic-settings 统一配置
│   ├── errors.py          # AppError 异常体系（config/provider/timeout/rate-limit/5xx/connection）
│   ├── logging.py         # 统一日志
│   ├── cost.py            # Usage + estimate_cost（价格表在 data/pricing.json）
│   ├── retry.py           # RetryPolicy + call_with_retry（只重试可重试异常）
│   ├── router.py          # Deployment + CooldownRegistry + FallbackChain
│   ├── resilience.py      # CircuitBreaker + ConcurrencyLimiter（W3-D1）
│   ├── metrics.py         # 手写 Prometheus text 指标（W3-D2）
│   ├── usage.py           # UsageLedger 成本账本（W3-D2）
│   └── client.py          # LLMClient：provider + retry + fallback + 成本
├── db/
│   ├── base.py            # DeclarativeBase + 约束命名约定（迁移里可用可预测的名字）
│   ├── models.py          # documents / chunks / conversations / chat_conversations / chat_messages / chunk_terms / usage_events
│   └── session.py         # async engine + sessionmaker（expire_on_commit=False）
├── rag/                   # W4 数据侧：解析 → 清洗 → 切片 → 向量化 → 入库 → 检索
│   ├── types.py           # ParsedDocument / ParsedPage / TextBlock 统一中间结构
│   ├── errors.py          # ParseError / EmbeddingError / DocumentTooLargeError 等
│   ├── parsing/           # pdf(PyMuPDF) / docx / pptx / image(DashScope OCR) + 分发
│   ├── cleaning/          # 去页眉页脚 / 合并硬换行 / 表格转 Markdown / 标题推断
│   ├── structure.py       # heading_path 面包屑，供 chunks.section 用
│   ├── chunking/          # 标题驱动切片 + 整句重叠 + 表格独立成块
│   ├── embedding/         # Embedder 协议 + DashScope(text-embedding-v3) + hash 替身
│   ├── indexing.py        # 文件级幂等入库（两层向量复用，只 flush 不 commit）
│   ├── search.py          # pgvector 余弦检索（与 HNSW 的 vector_cosine_ops 对齐）
│   ├── upload.py          # 上传落盘（安全文件名 + 20MB 上限 + 内容哈希前缀）
│   ├── lexical/           # W5：CJK bigram 分词 + BM25 打分 + chunk_terms 落库
│   ├── hybrid.py          # W5：vector / bm25 / hybrid 三模式 + RRF(k=60) 融合
│   ├── rerank/            # W5：qwen3-rerank 客户端 + 精排 pipeline（失败降级不报错）
│   ├── answer.py          # W5：拼 prompt + 强制引用编号 + 低置信拒答
│   ├── conversation.py    # W5：会话轮次 / 最近 3 轮窗口 / 早期提问摘要
│   └── rewrite.py         # W5：指代改写 + 意图分流（失败降级成原问题）
├── providers/
│   ├── base.py            # LLMRequest / LLMResponse / BaseProvider（2 个抽象方法）
│   ├── openai_compat.py   # OpenAI 兼容协议
│   ├── deepseek.py        # DeepSeek（继承 OpenAICompatProvider）
│   ├── mock.py            # 不联网的测试用 provider
│   ├── registry.py        # parse_model("provider/model") + 内置/运行期自定义注册表
│   ├── store.py           # 自定义提供商的读写与校验（data/providers.json，0600，密钥只写不读）
│   └── custom.py          # CustomProvider：运行期登记的第三方 OpenAI 兼容上游
└── api/
    ├── main.py            # create_app + 路由（/healthz、/v1/*、/admin/*、/、/app）
    ├── auth.py            # W6.5：可选 X-API-Token 鉴权（API_TOKEN 留空 = 不校验）
    ├── rag_routes.py      # POST /v1/documents + GET /v1/search（W4-D6，独立注册避免 main 膨胀）
    ├── rag_schemas.py     # DocumentOut / SearchHitOut / SearchResponse
    ├── rag_deps.py        # SessionDep / EmbedderDep / IndexerDep / SearcherDep（测试可替换）
    ├── ask_routes.py       # POST /v1/ask：检索 → 精排 → 生成 + 引用 + 拒答（W5-D4/D5）
    ├── ask_schemas.py      # AskRequest / AskResponse / AskCitationOut
    ├── agent_routes.py    # W7：POST /v1/agent/chat（SSE 工具轨迹帧）+ 审批答复端点
    ├── chat_routes.py     # W6.5 补 3：对话落库的五接口
    ├── chat_schemas.py    # 对话与消息的请求响应模型
    ├── mcp_routes.py      # W8：MCP 服务器的增删改查 + 试连探测
    ├── settings_routes.py # W8：工作目录的读写 + 弹原生选择框
    ├── sse.py             # SSE 帧的编码与心跳
    ├── schemas.py         # ChatCompletion / Extract 的 Pydantic 请求响应模型
    ├── deps.py            # get_client Depends 注入（测试可替换）
    ├── provider_routes.py # /v1/models + /admin/providers CRUD + models:discover（W6.5 补）
    ├── errors.py          # 统一错误体 + 全局异常处理器
    ├── middleware.py      # RequestIdMiddleware + AccessLogMiddleware + MetricsMiddleware
    └── page.py            # 单页调试台：对话 SSE / 抽取 / 运行状态 / M1 验收 / 检索调试（W4）

web/                       # React 控制台（构建产物挂到 /app/），149 个源文件 / 25673 行
├── DESIGN.md              # W8：视觉约定（容器 / 宽度 / 字号 / 组件映射 / 验收门槛）
├── src/
│   ├── lib/api.ts         # 全部端点 + 手写 SSE 解析 + 错误归一
│   ├── lib/app-state.ts   # 页面与设置抽屉的单一状态源（页签联合类型在这里）
│   ├── lib/tabs.ts        # 四个页面的定义（单一事实来源）
│   ├── components/        # 侧栏 / 顶栏 / 底部 tab 条（窄屏）/ 左下用户菜单 / 三态 + ui/（33 个基件）
│   │   ├── assistant-ui/  # vendor：assistant-ui 的元素词汇，只当参考，实际只 import 两个文件
│   │   └── ui/            # shadcn 基件 33 个（改动面写在 DESIGN.md）
│   └── features/          # chat / knowledge / ops / rag / settings 五个 feature 目录
└── README.md              # 前端说明（构建、选型、目录、局限）
```

## HTTP API（W2）

### 健康检查

```bash
curl -s http://127.0.0.1:8000/healthz
# {"status":"ok","service":"llm-app-lab","version":"0.2.0"}
```

### 非流式对话

```bash
curl -s -X POST http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"用一句话介绍你自己"}],"stream":false}'
```

返回 OpenAI 兼容结构：

```json
{
  "id": "req-xxxxxxxxxxxx",
  "object": "chat.completion",
  "created": 1793367666,
  "model": "deepseek-flash",
  "provider": "deepseek",
  "choices": [
    {"index": 0, "message": {"role": "assistant", "content": "..."}, "finish_reason": "stop"}
  ],
  "usage": {"prompt_tokens": 8, "completion_tokens": 35, "total_tokens": 43, "cost_usd": 0.0000444}
}
```

### SSE 流式对话

```bash
curl -sN -X POST http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"用一句话介绍你自己"}],"stream":true}'
```

响应是 `text/event-stream`，每个事件一行 `data: {...}`，最后以 `data: [DONE]` 结束：

```text
data: {"id":"req-...","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"我"}}]}
data: {"id":"req-...","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"是"}}]}
...
data: {"id":"req-...","object":"chat.completion.chunk","choices":[],"usage":{"prompt_tokens":33,"completion_tokens":79,"total_tokens":112,"cost_usd":0.0000338}}
data: [DONE]
```

**收尾那一帧带 `usage`**（`choices` 是空数组），并且这一次调用会记进 `/admin/usage` 的账本——W6.5 之前流式分支完全不记账，因为四层代码都把 usage 丢了。实现：请求体带 `stream_options: {"include_usage": true}`，provider 把最后一帧解析成 `StreamUsage` 通过 `on_usage` 回调回传，API 层在 `[DONE]` 之前补发这一帧并 `ledger.record(...)`。**拿不到就绝不估算**：客户端中途断开或上游没给 usage，这一次就不记账——宁可账本少一行，不要账本里有一行假数据。

服务端对空闲流每 15 秒发一次 `: ping\n\n` 心跳；客户端断开时会关闭上游连接，避免 provider 继续生成。

### 结构化抽取

```bash
curl -s -X POST http://127.0.0.1:8000/v1/extract \
  -H 'Content-Type: application/json' \
  -d '{
    "text": "张三今年30岁，擅长Python和FastAPI。",
    "schema": {
      "type": "object",
      "properties": {
        "name": {"type": "string"},
        "age": {"type": "integer"},
        "skills": {"type": "array", "items": {"type": "string"}}
      },
      "required": ["name", "age", "skills"]
    }
  }'
```

返回：

```json
{"id":"req-...","object":"extraction","data":{"name":"张三","age":30,"skills":["Python","FastAPI"]},"usage":{...}}
```

### 错误格式与请求 ID

所有错误统一为：

```json
{"error":{"code":"invalid_request","message":"请求参数校验失败","request_id":"req-...","detail":[...]}}
```

常见状态码：422 参数校验失败、429 上游限流、502 上游错误、504 上游超时、500 内部错误。每个响应都带 `X-Request-ID` 响应头，响应体里的 `id` 与它一致，便于排查日志。

## 网关能力（W3）

W2 是一个能跑的 HTTP 服务；W3 把它变成「下游挂了也不会把请求堆死」的网关。

| 能力 | 关键参数 | 行为 |
|---|---|---|
| 重试（W1） | `max_attempts=3`、`min(8s, 0.5×2^(n-1))` + jitter | 只重试白名单异常：超时 / 429 / 5xx / 连接错误；400、401、404 直接抛 |
| 熔断 | 连续 3 次失败 → OPEN，冷却 30s | OPEN 期间直接快速失败；冷却结束进 HALF_OPEN，**只放 1 个探针**，成功才回 CLOSED |
| 并发闸门 | `MAX_CONCURRENCY=8`、`QUEUE_TIMEOUT_S=5` | 超过 8 个在跑就排队，排队超 5s 返回 503；`ConcurrencyLimitError` 刻意不继承 `ProviderError`，不占重试配额 |
| 超时分级 | `CONNECT_TIMEOUT_S=5`、`READ_TIMEOUT_S`（未设回退 `TIMEOUT_S=30`） | 连接慢和生成慢分开判，避免长回复被短连接超时误杀 |
| 成本账本 | 内存 `deque(maxlen=1000)` + 全量累计 | 每次调用按 provider 返回的 usage + `data/pricing.json` 算 `cost_usd` |
| 指标 | 3 个：counter / histogram(12 桶) / gauge | `/metrics` 暴露 Prometheus text 格式，直接可接真实 Prometheus |
| 日志 | JSON 一行一条 | 含 `request_id` / `method` / `path` / `status` / `latency_ms`，与响应头 `X-Request-ID` 对得上 |

### `/metrics`

```bash
curl -s http://127.0.0.1:8000/metrics
```

真实输出（histogram 只保留 2 档，其余桶同构省略）：

```text
# HELP llm_gateway_requests_total Total HTTP requests handled by the gateway.
# TYPE llm_gateway_requests_total counter
llm_gateway_requests_total{method="GET",path="/healthz",status="200"} 1
llm_gateway_requests_total{method="POST",path="/v1/chat/completions",status="200"} 2
# HELP llm_gateway_request_duration_seconds HTTP request latency in seconds.
# TYPE llm_gateway_request_duration_seconds histogram
llm_gateway_request_duration_seconds_bucket{method="POST",path="/v1/chat/completions",le="0.5"} 0
llm_gateway_request_duration_seconds_bucket{method="POST",path="/v1/chat/completions",le="1"} 2
...
llm_gateway_request_duration_seconds_sum{method="POST",path="/v1/chat/completions"} 1.681395554
llm_gateway_request_duration_seconds_count{method="POST",path="/v1/chat/completions"} 2
# HELP llm_gateway_in_flight_requests HTTP requests currently being processed.
# TYPE llm_gateway_in_flight_requests gauge
llm_gateway_in_flight_requests 0
```

延迟直方图 12 档：`0.005 / 0.01 / 0.025 / 0.05 / 0.1 / 0.25 / 0.5 / 1 / 2.5 / 5 / 10 / 30` 秒。用 Histogram 不用 Summary，是因为 Summary 的分位数在进程重启后不可聚合，Prometheus 侧也拿不到 `histogram_quantile`。

### `/admin/usage`

```bash
curl -s http://127.0.0.1:8000/admin/usage | python -m json.tool
```

```json
{
  "requests": 1,
  "prompt_tokens": 8,
  "completion_tokens": 25,
  "total_tokens": 33,
  "cost_usd": 3.24e-05,
  "by_model": {
    "deepseek-flash": {"requests": 1, "prompt_tokens": 8, "completion_tokens": 25, "cost_usd": 3.24e-05}
  },
  "recent": [
    {"request_id": "req-c338647977b5", "route": "/v1/chat/completions", "model": "deepseek-flash",
     "prompt_tokens": 8, "completion_tokens": 25, "cost_usd": 3.24e-05, "latency_ms": 825, "total_tokens": 33}
  ]
}
```

`recent` 只保留最近 1000 次调用，累计值不受影响 —— 内存账本的意义是「进程活着就能看」，不是持久化审计。

### `/admin/resilience`

```bash
curl -s http://127.0.0.1:8000/admin/resilience | python -m json.tool
```

```json
{
  "circuit_breakers": {},
  "concurrency": {"max_concurrency": 8, "in_flight": 0, "queue_timeout_s": 5.0},
  "timeouts": {"connect_s": 5.0, "read_s": 30.0}
}
```

`circuit_breakers` 只在**失败**时写 key（形如 `{"deepseek/deepseek-chat": "open"}`），成功调用不会留下记录——所以健康运行时它总是 `{}`。这个端点是做演示页时补的：`CircuitBreaker.snapshot()` 早就写好了，但在 `src` 里零调用方，熔断状态此前只能靠日志推断，`/metrics` 和 `/admin/usage` 都看不见。

### 为什么中间件全是手写 ASGI

`RequestIdMiddleware` / `AccessLogMiddleware` / `MetricsMiddleware` 都直接实现 `__call__(scope, receive, send)`，**没有用 Starlette 的 `BaseHTTPMiddleware`**。原因：`BaseHTTPMiddleware` 会把响应体重新包一层可读流再转发，对 SSE 这种长连接会破坏「一块一块往外推」的语义，表现为客户端收不到逐块输出、或心跳被缓冲住。

三个中间件的注册顺序是 `CORS → RequestId → AccessLog → Metrics`，实际执行顺序相反（后注册的先进入请求、最后退出响应），这样 `Metrics` 能拿到最完整的耗时，而 `/metrics` 自身被排除在统计外，避免抓取请求污染自己的 QPS。

各能力的**局限**写在 `docs/progress.md` 的「W3 有意未做」里；与 LiteLLM 同类设计的差异见 [`docs/litellm-对照.md`](docs/litellm-对照.md)。

## 容器化（W3-D4）

```bash
docker compose up -d --build     # app + postgres(pgvector) + redis
curl -s localhost:8000/healthz   # {"status":"ok",...}
docker compose down -v
```

一条命令验证全部断言（起服务 → 等 healthy → 查 /healthz、密钥、非 root、pgvector、redis → 真实对话 → 清理）：

```bash
bash scripts/compose_smoke.sh        # 输出 COMPOSE SMOKE OK
```

### 三个服务

| 服务 | 镜像 | 作用 |
|---|---|---|
| `app` | 本仓库 `Dockerfile`（多阶段） | 网关本体，非 root，暴露 8000 |
| `postgres` | `pgvector/pgvector:pg16` | W4 的 pgvector 检索。**故意不用裸 `postgres`**，否则 W4 第一天要换镜像重灌数据 |
| `redis` | `redis:7-alpine` | W4 缓存 / 分布式冷却。W3 先起好备用 |

三个服务都带 healthcheck，`app` 用 `depends_on: condition: service_healthy` 等依赖就绪，不是只等端口开。

### 镜像大小：实测 1603 MiB → 228 MiB（W4 后 485 MiB）

同一份代码、同一台机器，四种写法实测（`docker image inspect -f '{{.Size}}'`）：

| 写法 | 大小 | 说明 |
|---|---|---|
| `python:3.12` 全量 + 单阶段 + `pip install` | **1603.4 MiB** | 最朴素的写法，构建工具链全留在镜像里 |
| `python:3.12-slim` + 单阶段 + `pip install` | 244.8 MiB | 换了 slim 基础镜像 |
| `python:3.12-slim` + **没有** `.dockerignore` | 441.3 MiB | `.venv`(138M) / `.git` / 测试 / 缓存全被拷进镜像，**且 `.env` 一起进去了** |
| `python:3.12-slim` + 多阶段 + uv + 非 root（W3 收口） | 227.9 MiB | 7 层，其中 `.venv` 一层 48.1 MB，基础镜像本身 169.1 MiB |
| 同上 + **W4 RAG 依赖**（本仓库当前） | **485.1 MiB** | 净增 257.2 MiB：PyMuPDF 64 / psycopg libpq 51 / SQLAlchemy 28 / lxml 12 / Pillow 7 MB 等 |

降幅 **85.8%**（少了 1375.5 MiB）。两个结论值得单独记：

1. **换基础镜像比多阶段更有用**：slim 一步就省掉 1358.6 MiB，多阶段在 slim 之上只再省 16.9 MiB（去掉 pip 缓存和构建工具）。所以「多阶段」不是省钱主力，它的价值是**镜像里没有编译器和 pip 缓存**（`gcc` 不存在）+ 构建缓存可复用。
2. **不写 `.dockerignore` 是安全问题，不只是体积问题**：对照组镜像里 `/app/.env` 真实存在，`grep -c LLM_API_KEY` = 1，也就是说镜像一旦被推到公开仓库，Key 就跟着出去了。后续 `RUN rm` 也删不掉——它还在历史层里。

### 关键实现（每条都有代价，写在 Dockerfile 注释里）

- **多阶段**：builder 里 `uv sync`，runtime 只 `COPY --from=builder /app/.venv`。
- **`uv sync --frozen`**：`uv.lock` 与 `pyproject.toml` 不一致时直接失败，不会在构建时悄悄解析出新版本。
- **`--no-editable`（踩过的坑）**：`uv sync` 默认把本项目以可编辑方式装成 `site-packages/lab.pth`，指向 `/app/src`；runtime 阶段没有 `src/`，启动就是 `ModuleNotFoundError: No module named 'lab'`。改成装 wheel 后，包和包内数据（`src/lab/data/pricing.json`）都在 `site-packages` 里了。
- **非 root**：`uid/gid 10001`，`/app` 不可写，容器里没有 shell 登录用户。
- **健康检查用 `python -c urllib`**：slim 镜像没有 `curl`，为一次探活多装一个包不划算。
- **密钥只在运行时注入**：`docker run --env-file .env` 或 compose 的 `env_file`（`required: false`，没写 `.env` 也能起来，只是调不通上游）。

## 演示

`GET /` 是一个不用构建、不用前端框架的原生单页（`src/lab/api/page.py`，1,012 行）。前四个 tab 逐个对应 M1 的验收点，第五个是 W4 的检索调试台；页面上每个数字都来自真实请求——不是设计稿，也不是 mock。

> W6.5 之后另有一套 React 控制台挂在 `/app/`，见下一节。旧单页保留，因为它的输出被测试逐字节断言（`tests/api/test_api_web.py` 比对 `INDEX_HTML` 的 sha256），删了测试就红。

### ① 对话（SSE 打字机）

![对话页](docs/screenshots/sse-demo.png)

浏览器用 `fetch` + `ReadableStream` 接 `/v1/chat/completions`，逐字渲染 SSE；上方显示首块耗时 / 总耗时，底部给出本次 `request_id`。同一页还有「非流式」按钮，直接显示 `tokens` 与 `cost`。

### ② 结构化抽取

原文 + 可编辑 JSON Schema 两个输入框，返回校验后的对象与本次成本。第二个按钮故意喂「含糊原文」，用来暴露 schema 的边界：当前只映射 `type` / `required`，`minLength` / `minimum` 这类约束还没实现（W4 补）。

### ③ 运行状态

![运行状态页](docs/screenshots/demo-ops.png)

四张卡直接打真实端点：`/metrics`（前端手写解析 Prometheus 文本，含均值与 `p95 ≤`）、`/admin/usage`（累计 tokens / 成本 / by_model / 最近请求明细）、`/admin/resilience`（熔断器状态 / 并发占用 / 两档超时）、日志追踪（给出 `docker compose logs app | grep <request_id>`）。指标表会过滤掉本页自己的轮询（`/admin/*`、`/metrics`、`/`），否则 4 秒一次的刷新会一直改写 `requests_total`。

### ④ M1 验收对照

![M1 验收对照](docs/screenshots/demo-m1.png)

把 M1 的 5 条验收点逐条写成「本页怎么演示 + 命令行怎么验证」，面试时对着这一页讲即可。

```bash
# 命令行版（流式）：-N 关掉 curl 的缓冲，否则看不到逐块输出
curl -N --noproxy '*' http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"用一句话介绍你自己"}],"stream":true}'
```

### ⑤ 检索与问答（W4 / W5）

![检索调试](docs/screenshots/demo-rag.png)

左卡上传一份文档（`POST /v1/documents`，新建返回 201、内容重复返回 200 且 `created=false`），右卡输入 query 调 `GET /v1/search`：每条命中显示文件名 / 第几页 / 章节 / `kind` / `score` 与 `distance`，并把命中的词高亮。页码与章节直接来自 `chunks.page` 和 `chunks.section`——这两个字段是 DB 约束，不是提示词。

截图里 `provider=api`：库里 1587 条向量是用真实 `text-embedding-v3` 重灌的（166 次请求 / 337,128 tokens / 92.2s / ≈¥0.17），所以 `distance 0.41` 是真实语义距离。换成 `hash` 替身时同一条 query 的距离在 0.90 附近、命中基本是随机的 —— 前后对照写在 [`docs/decisions-w4.md`](docs/decisions-w4.md) 的 D18。

同一面板的第三张卡是 W5 的问答（`POST /v1/ask`）：提问 → 混合检索 → `qwen3-rerank` 精排 → 生成。

![检索与问答](docs/screenshots/demo-ask.png)

模型只能在正文里写 `[n]`，引用卡片由后端按编号生成（文件名 / 第几页 / 章节 / 余弦距离 / `chunk_id`）。
截图这一问：`mode=hybrid`、`tokens 1774`、端到端 `1952ms`、精排 `279.53ms / 6893 tokens`，
两条引用落在 DPR 论文的第 2、3 页。点「查看同页上下文」会拿该片段原文再检索一次、落在上面检索卡的命中里——
没有 PDF 预览，所以"定位"是定位到同一页的相邻切片，而不是假装能打开原文。
面板还会显示「无效引用」（模型写了不存在的编号）与「有片段未被引用」，这两个信号都不藏起来。

## Web UI（W6.5）

React 19 + Vite 8 + Tailwind 4 + shadcn/ReUI 的控制台，源码在 [`web/`](web/)，构建产物由后端挂在 `/app/`。详细说明见 [`web/README.md`](web/README.md)。

四个页面：**对话**（流式与非流式对照 + 多轮上下文 + 服务端会话持久化）、**检索**（上传入库 + 三模式检索 + 索引模型信息条）、**问答**（强制引用 + 三种拒答 + 可选回答模型）、**运行状态**（用量账本 / 熔断 / 并发 / Prometheus）。

侧栏是一列：品牌 → `开启新话题` → 四个页面 → 话题列表（按今天/昨天/更早分组，行内改名与删除）→ 左下「模型提供商」入口（密钥数量摘要 + 管理/重新检测）。顶栏切换深浅色；`auth_required` 为真时才出现「访问令牌」按钮。

```bash
# 开发（vite 5173，代理 /v1 /admin /healthz /metrics 到后端 8000）
cd web && corepack enable && pnpm install && pnpm dev

# 生产构建（资源前缀必须与挂载点一致）
cd web && VITE_BASE=/app/ pnpm build
```

容器里这一步由 `Dockerfile` 的 `web` stage 完成（`node:24-slim` → `pnpm build` → 运行时只 `COPY` 产物），所以 `docker compose up -d --build` 之后 `/app/` 直接可用。

### 鉴权（可选）

`API_TOKEN` 留空时**完全不校验**，`docker compose up` 之后打开就能用。要开启：

```bash
# .env 里设一个值，重启后端
API_TOKEN=your-secret-token
```

开启后只有 `/v1/*` 与 `/admin/*` 需要请求头 `X-API-Token`；`/`、`/app/`、`/healthz`、`/metrics` 永远匿名可达（容器健康检查、Prometheus 抓取、打开页面都依赖这一点）。

`API_TOKEN` 配了值时 `/healthz` 的 `auth_required` 变成 `true`，Web UI 会自动出现「访问令牌」入口（顶栏 + 左下菜单）；留空时这个入口根本不渲染 —— 填了也没用的输入框只会让人困惑。令牌存在 `localStorage["lab.apiToken"]`，只保存在当前浏览器。

> 为什么用 `Depends` 而不是 ASGI middleware：middleware 在路由匹配前执行，没法按路径区分，只能维护白名单——漏了 `/healthz` 容器会反复重启，漏了 `/metrics` 监控全瞎，漏了 `/` 打开页面先弹 401。「忘记给某个路由加保护」的爆炸半径远小于「白名单写错」。

### 自定义模型提供商

除了 `.env` 里那个默认上游，还可以在运行期登记**任意 OpenAI Chat Completions 兼容**的第三方网关（自建 vLLM / Ollama / 聚合网关 / 厂商的兼容层）。登记之后它会成为 `/v1/chat/completions` 里 `model` 字段的一个可选目标。

入口在 Web UI：顶栏「令牌」→ 设置抽屉 → **模型提供商** tab（同一处也管访问令牌）。对话页输入框下方会出现模型选择器。

```bash
# 也可以直接打接口（需要先配 API_TOKEN 的话就带上 X-API-Token）
curl -s -X POST http://127.0.0.1:8000/admin/providers \
  -H 'Content-Type: application/json' \
  -d '{"id":"acme-gateway","label":"公司网关","base_url":"https://gateway.example/v1","api_key":"sk-...","models":["gpt-4o-mini","qwen3-32b"]}'

# 列表永远不会回传密钥明文，只给末四位提示
curl -s http://127.0.0.1:8000/admin/providers
# {"providers":[{"id":"acme-gateway","label":"公司网关","base_url":"https://gateway.example/v1",
#   "protocol":"openai-chat","has_key":true,"key_hint":"sk-…4f2a","models":[...],"created_at":1762...}],
#  "reserved_ids":["deepseek","mock","openai"],"protocols":["openai-chat"],"max_models":200}

# 让服务端去问上游要模型目录（浏览器永远拿不到密钥，所以这一步必须在服务端做）
curl -s -X POST http://127.0.0.1:8000/admin/providers/acme-gateway/models:discover
# {"models":["gpt-4o-mini","qwen3-32b"],"error":null}   失败时 error 里是原因，HTTP 仍是 200
```

**模型名就是 `provider id + / + 上游模型名`**：登记完 `acme-gateway` 之后，请求 `acme-gateway/gpt-4o-mini` 会打到 `https://gateway.example/v1`，请求体里的 `model` 被剥成 `gpt-4o-mini`。这个前缀规则和内置的 `deepseek/deepseek-flash` 完全一致——`parse_model()` 一个函数管两种来源。

```bash
curl -s http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"acme-gateway/gpt-4o-mini","messages":[{"role":"user","content":"用一句话解释什么是向量检索。"}]}'

# GET /v1/models 把两边的目录合在一起，priced 表示本地价格表里有没有这一条
curl -s http://127.0.0.1:8000/v1/models
```

| 设计 | 做法 | 为什么 |
|---|---|---|
| **只写不读** | 密钥存服务端 `data/providers.json`（权限 `0600`），GET 只返回 `has_key` + `key_hint`（末 4 位） | 浏览器里存第三方密钥等于任何 XSS 都能拿走；密钥只用两次——发给上游、以及用户自己填的那一次 |
| **配置进文件，不进 DB** | JSON + tmp/`os.replace` 原子写，不做 Alembic 迁移 | 这是配置不是业务数据，没有关联查询也没有多写者；换表要多一条迁移、多一个 session 依赖，收益是负的 |
| **不缓存** | 每次读 `data/providers.json`（KB 级） | 用一次文件读换掉一整类缓存失效竞态。写操作后仍然 `cache_clear()`，因为 provider 实例要重建 |
| **未知模型不崩** | `try_estimate_cost()` 返回 `(0.0, False)`，`GET /v1/models` 里 `priced=false` | 第三方模型必然不在 `data/pricing.json` 里；原来对未知模型抛 `ConfigError` 会让新登记的第一个请求直接 502 |
| **点名失败就报错** | 带 `/` 且不在已知 deployment 里的模型 → **422 `unknown_model`**；裸模型名仍退默认 | 静默降级到这个项目的默认上游，等于把用户的数据发给了一个他没选的厂商——见下面「一次真实的静默失败」 |
| **provider id 不可改** | 编辑表单里它是 disabled | 它是模型前缀，改了等于悄悄换掉所有在用的模型名 |

**单价表怎么补**：`data/pricing.json` 目前只有 `deepseek/deepseek-flash` 一条。第三方模型的成本会记成 0 并标 `priced=false`——账本里能看出「这条请求没被计价」，而不是编一个价格。要计价就照着已有条目的格式加一条。

**一次真实的静默失败**（这个功能写完、端到端跑起来才暴露）：选中 `acme-gateway/gpt-4o-mini`，然后在设置里把这个 provider 删掉，再发消息——**HTTP 200，内容正常，没有任何报错**。原因是 `FallbackChain._ordered()` 找不到匹配就返回全部 deployment，于是请求打到了 `.env` 里的默认上游。用户以为在跟自己的网关对话，实际拿到的是别人的模型，账记在默认 key 上。修法是 `LLMClient._resolve_requested()`：带 `/` 的模型名是**显式点名**，匹配不上就 422；不带 `/` 的裸名（OpenAI 兼容写法）才允许退默认。前端配套自愈——本地存着的模型从清单里消失了就把选择清空，**不替用户挑替代品**，并在 `state.tsx` 里给 `unknown_model` 单独的文案与「不提供重试按钮」。

```bash
# 三种检索模式：vector（纯向量）/ bm25（纯关键词）/ hybrid（RRF 融合，默认）
curl -s --get 'http://127.0.0.1:8000/v1/search' \
  --data-urlencode 'q=货币政策操作框架' --data 'mode=hybrid' --data 'top_k=5'

# 精排开关：默认 true（20 候选 → qwen3-rerank → top_k），失败自动降级不报错
curl -s --get 'http://127.0.0.1:8000/v1/search' \
  --data-urlencode 'q=注意力机制解决了什么问题' --data 'rerank=false'
```

`/v1/search` 的响应除了 `hits[]`，还带 `mode` / `rerank{applied,candidates,took_ms,tokens,overlap,reason}`；
每条命中带 `vector_rank` / `lexical_rank` / `matched_by`（`vector` / `lexical` / `both`）与 `rerank_score`，
所以「这条是向量召回的、还是关键词召回的、精排把它挪了几位」都能从响应里读出来。

```bash
# 生成 + 强制引用 + 拒答（不带 session_id 就是单轮）
curl -s -X POST http://127.0.0.1:8000/v1/ask \
  -H 'Content-Type: application/json' \
  -d '{"question":"混合检索为什么用 RRF 而不是把两路分数加权相加？","top_k":5,"mode":"hybrid"}'

# 多轮：把上一轮拿到的 session_id 带上，"那第二点呢" 会先被改写成完整问题
curl -s -X POST http://127.0.0.1:8000/v1/ask \
  -H 'Content-Type: application/json' \
  -d '{"question":"那第二点呢？","session_id":"req-xxxx"}'
```

`/v1/ask` 的响应用四个字段把「有没有答、依据是什么、答得干不干净」分开：

| 字段 | 含义 |
|---|---|
| `abstained` / `reason` | 低置信直接拒答（最相关片段余弦距离 > `ANSWER_DISTANCE_THRESHOLD`，默认 0.55），拒答时不调用生成模型，`tokens=0` |
| `citations[]` | 后端生成的引用快照：`index` / `filename` / `page` / `section` / `quote` / `chunk_id` / `distance`，模型只能在正文里写 `[n]` |
| `invalid_citations[]` | 模型写了但不存在的编号（越界），单独列出来而不是悄悄丢掉 |
| `uncited` | 正文里一次都没被引用的片段存在时为 true |
| `rewritten_question` / `turn_index` / `session_id` | 多轮：实际用于检索的改写句、轮次、会话号（落 `conversations` 表，便于复盘「是检索错了还是改写带歪了」） |

实测口径（本机、21 份文档 1587 个切片、`text-embedding-v3` 真向量）：精排平均 **287 ms** / 6 次查询
**35,836 tokens**（≈¥0.018）/ 重排前后 top-5 重合率 **50%**；`/v1/ask` 一次可答问题约 **1.1–1.3k tokens**、
端到端 **2.2 s**，拒答路径 **0 token**。数字与取舍都写在 [`docs/decisions-w5.md`](docs/decisions-w5.md) 的 D2–D5。

### 对话持久化（`/v1/chat/conversations`）

`/v1/chat/completions` 本身是**无状态**的（不碰数据库，Postgres 没起也能聊），会话的保存是独立的第二次请求：

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/v1/chat/conversations` | 列表（`id / title / model / message_count / preview / created_at / updated_at`），按 `updated_at` 倒序 |
| `PUT` | `/v1/chat/conversations/{uuid}` | **全量覆盖**（不是增量 append），`id` 由客户端生成 |
| `GET` | `/v1/chat/conversations/{uuid}` | 读全文 |
| `PATCH` | `/v1/chat/conversations/{uuid}` | 只改标题 |
| `DELETE` | `/v1/chat/conversations/{uuid}` | 删除（`chat_messages` 级联） |

三条与 MVP 直觉不同的设计：

- **`id` 由客户端给 uuid**。真实顺序是「先开口说话，说完才想起来该存」；服务端分配 id 就得 POST → PUT 两次往返。客户端 uuid 一步到位，而且天然幂等 —— 重试、多标签页、网络抖动都只会写同一行。
- **全量覆盖而不是增量 append**。一次对话几十条消息，重写代价远小于维护增量打点；而且全量天然幂等。
- **保存失败不能挡住对话**。前端把保存当成「尽力而为的第二次请求」，失败只 toast 一次，不阻断输入框。

并发保护做在两端：前端有「飞行中指纹」守卫（同一个内容指纹在请求飞行期间不重复发），后端在 `save_conversation` 的事务开头取 `pg_advisory_xact_lock(hashtextextended(id, 0))`。选咨询锁而不是 `SELECT ... FOR UPDATE` 的原因是**会话第一次保存时还没有行可锁**；事务结束自动释放，不需要额外解锁路径。

> 为什么不是 localStorage：会话要跨浏览器、要在 `/app/` 与将来的移动端之间共享，而且它本来就该和 `usage_events` 一样落在服务端。代价是 RAG 的 retrieval/问答部分依赖 Postgres —— 但对话页不依赖，这一点被刻意保住了。

### 索引与精排的真实模型名（`GET /v1/index-info`）

```json
{
  "embedding_provider": "local",
  "embedding_model": "text-embedding-qwen3-embedding-0.6b",
  "dim": 1024,
  "rerank_enabled": true,
  "rerank_provider": "local",
  "rerank_model": "qwen.qwen3-reranker-4b"
}
```

这个端点存在的理由：`EMBEDDING_PROVIDER=local` 时真正干活的是 `LOCAL_EMBEDDING_MODEL`，而 `EMBEDDING_MODEL` 仍然是 DashScope 的默认值 —— 照着配置回显会让界面长期显示一个**从来没被调用过**的模型名。修法不是在调用点打补丁，是把真名变成协议的一部分：`Embedder` 协议现在有 `model` / `provider` 两个属性，三个实现各自返回自己的；`RerankOutcome` 也有 `model`。`/v1/search` 的 `model` 在 `mode=bm25` 时返回 `null`（那次根本没向量化，回一个模型名是撒谎）。

检索页只给**只读**信息条，不给 embedding 模型下拉 —— `chunks.embedding` 是 `vector(1024)`，存的是某一个模型的向量，请求时换模型会让 query 与库内向量不在同一空间，余弦距离照样给数、照样 200，但排序是噪声。「看起来正常的错答案」比报错恶劣。问答页则可以选**生成**用的模型（`POST /v1/ask` 的 `model` 字段），那一层换成不同 LLM 是安全的。


## MCP 服务器（W8）

把 [MCP（Model Context Protocol）](https://modelcontextprotocol.io/) 服务器接进 Agent：一台服务器一条连接，它暴露的每个工具都会自动进 Agent 的工具列表，模型能直接调用，不需要改代码。

两种传输都支持：**stdio**（本机子进程，通常 `npx` 一个服务器包）和 **Streamable HTTP**（远端服务；注意不是老的 SSE 传输）。

配置文件是 `data/mcp-servers.json`（不在 `.env` 里，理由同工作目录：这是运行时设置，改完下一个请求就生效，不需要重启）：

```json
{
  "version": 1,
  "servers": [
    {
      "id": "filesystem",
      "label": "本机文件",
      "transport": "stdio",
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp/sandbox"],
      "env": {},
      "enabled": true,
      "kind": "read",
      "timeout_s": 60
    }
  ]
}
```

界面入口在**设置抽屉 → MCP 服务器**，也可以直接打接口（都在 `/admin` 下，`:id` 是服务器 id）：

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/admin/mcp-servers` | 列表 + 配置层的问题清单 + 允许的 transport/kind + 配置路径 |
| `POST` | `/admin/mcp-servers` | 新增（201） |
| `PATCH` | `/admin/mcp-servers/{id}` | 改；`env` 不传 = 不改，传 `{}` = 清空 |
| `DELETE` | `/admin/mcp-servers/{id}` | 删 |
| `POST` | `/admin/mcp-servers/{id}/probe` | 真连一次，把发现到的工具名报回来 |

几个刻意的设计：

- **工具名是 `mcp__{服务器id}__{工具名}`**。`TOOL_NAME_PREFIX = "mcp__"`，而 **服务器 id 故意不允许下划线**（`^[a-z][a-z0-9-]{0,31}$`）—— 这样「第一个 `__` 就是 id 的结尾」永远成立。否则 `(id="a__b", tool="c")` 和 `(id="a", tool="b__c")` 会拼出同一个名字。
- **校验宁严不宽**：`transport=stdio` 却给了 `url`、`transport=http` 却给了 `command`、env 键名不合法、字段名拼错（`timeout_seconds` / `arg` / `environment`）—— **一律拒绝**，不做「猜你想写什么」。理由：MCP 配错的表现是「工具列表里少了几个工具」，看起来一切正常，自己去找会找到崩溃。
- **密钥只写不读**：`env` 里的值和 `url` 里的凭据在列表接口里全部打码（只给键名、末四位和一个「有没有配」的布尔）。界面要「测试连接」时用**已保存的配置**，而不是让前端把明文回传 —— 那等于多开一条把密钥吐出来的路。所以界面上的流程是「先保存，再测试」；保存不会因为连不上而失败。
- **保存成功 ≠ 连接成功**：每次增删改都会尝试重连（`follow_disk=True`，管理器会重新读盘上的配置），重连失败只在响应的 `reload_error` 里说，不影响保存本身。
- **`kind` 是权限声明**：`read` / `write` / `dangerous`。目前它只用于展示与筛选，不会自动给写操作加审批 —— MCP 工具的参数结构由对端定义，本仓不知道哪个参数是路径，硬套审批只会误伤。
- **工具名去重**：两台服务器 id 不同不会撞；会撞的是**名字截断到 64 字符之后**。撞了给后者加 `_2` 序号，**绝不静默丢掉** —— 丢掉的话模型会以为那个工具不存在。
- **`lab doctor` 会逐台真连一遍**（`build_manager` → `start()` → `diagnostics()` → `stop()`）。全部连不上才阻断启动；只坏一两台只报不拦。没配就是 `✓ 没有配置（不影响使用）`，不假装自己检查了什么。

外部依赖：**stdio 传输需要本机有 `npx` / `node`**。这也是 `lab doctor` 会连一遍的原因 —— 缺 node 时报错出现在 doctor 里，而不是等到模型在对话中调工具才炸。

已知局限：**工具列表只在连接建立时发现一次**，不支持服务端 `tools/list_changed` 通知。改了服务器的工具需要删掉重加或重启服务。

## 工作目录与文件工具（W8）

给模型一套**只能在指定目录里干活**的文件工具。目录由用户在设置里选，存在 `data/settings.json`：

```bash
GET    /admin/settings                       # 读当前工作目录与状态
PUT    /admin/settings/working-directory     # 直接写一个绝对路径
POST   /admin/settings/working-directory/pick # 弹系统原生「选文件夹」对话框
DELETE /admin/settings/working-directory     # 清空
POST   /admin/settings/workspaces            # 在默认位置建一个空目录并设为工作目录
```

为什么由后端弹原生对话框：**浏览器拿不到文件夹的绝对路径**。`<input webkitdirectory>` 只给相对路径，File System Access API 给的是不透明句柄 —— 后端要的是一个能传给 `open()` 的字符串。四条平台实现故意不统一（Windows `FolderBrowserDialog`、macOS `osascript choose folder`、Linux `zenity` 优先再 `kdialog`、兜底 tkinter），Windows 那条必须加 `-STA`，否则 .NET 直接报 `Current thread must be set to single thread apartment (STA) mode`。

### 六个工具

| 工具 | 类型 | 干什么 |
|---|---|---|
| `list_directory` | read | 列目录（`depth` 最多 5 层） |
| `read_file` | read | 读文件（正文带 sha256 前 12 位，写回时要回传这个哈希） |
| `search_files` | read | 按文件名与内容搜（默认 100 条，最多 500） |
| `write_file` | **write** | 新建或覆盖（覆盖必须带 `expected_hash`） |
| `edit_file` | **write** | 把 `old_string` 换成 `new_string`（必须唯一匹配） |
| `delete_file` | **write** | **只删单个文件，不删目录** |

三个写工具在注册表里都是 `kind="write"` + `needs_approval=True`，也就是**每次调用都要人点一次头**（见下一节）。

`file_root is None`（没配工作目录）时**根本不注册这三个工具**。这不是偷懒：注册了它们，模型会看到工具、兴冲冲去调、拿到「请先设置工作目录」，然后转头向用户解释一个它根本解决不了的问题。少给模型几个工具，比给它一堆必然会失败的工具好。

目录被删掉（`state="missing"`）时反过来**仍然注册**，每次调用返回「目录不存在，请到设置页重新选择」—— 工具凭空消失比报错更难排查。

### 六道防线

威胁模型要说清楚：**这里不做 OS 级沙箱**（没有 bwrap / Landlock / Seatbelt / 容器）。对手不是恶意程序 —— 用户在自己机器上跑自己的东西，真要逃逸不需要绕过我们 —— 而是**模型给出的路径**：`../../etc/passwd`、指向目录外的符号链接、把 `/dev/zero` 当普通文件读。

| 防线 | 做法 | 为什么必须这样 |
|---|---|---|
| 路径包含 | 先 `resolve()` 再 `is_relative_to(root)` | 字符串前缀匹配会被 `../` 绕过；而且 `/tmp/work` 和 `/tmp/work2` 前缀相同 |
| 符号链接 | 先 `is_symlink()` 看原始路径，再看 `resolve()` 的结果 | 链接可以指向任何地方，只看字面路径等于没查 |
| 文件类型 | `stat.S_ISREG()` | 读 `/dev/zero` 会一直读到 1MB 上限，表现成「服务卡住了」 |
| 单文件上限 | 1 MB **拒绝**，不截断 | 截断会让模型以为文件就到这儿了，然后基于半份内容回答 |
| 行数上限 | 2000 行，并明确写「还有 N 行未显示」 | 静默截断 = 模型基于半份内容推理 |
| 编码 | 强制 UTF-8 + `errors="replace"` + **显式标注替换过** | 静默替换会让模型以为读到的是原文 |

判断顺序**必须先解析后判断包含**，不能反过来做字符串前缀匹配：`/root/../../etc/passwd` 的字面前缀是 `/root/`，解析之后在 `/etc` 下。

### 写操作上的几个取舍

- **覆盖必须带 `expected_hash`**。`read_file` 会把 sha256 前 12 位写进正文（不是单独字段，因为模型只看得到 `content`）；`write_file(mode="overwrite")` 要求回传它。听起来像仪式，但它拦的是真实场景：模型读了文件 → 用户自己顺手改了一行 → 模型写回，用户的改动被静默覆盖且事后无人知道。带上哈希之后就变成「工具报错 → 模型重新读 → 模型看到用户的新改动」。
- **`edit_file` 要求 `old_string` 唯一匹配**（除非 `replace_all=True`）。多处命中就拒绝执行、让模型带更多上下文重来。「随便改第一处」在代码里是灾难 —— 改错一行，不留痕迹。唯一匹配顺带也是一层版本校验：内容被改过之后往往就匹配不上了。
- **`delete_file` 不删目录**。`shutil.rmtree` 的误删范围太大：模型把 `path` 写成工作目录根，就是整棵树没了，git 之外无从恢复。要删目录请用户自己动手。
- **不自动 `mkdir -p` 父目录**：写一个不存在的路径多半意味着路径算错了，替它创建只会把错误埋起来。
- **没有 `grep_files`** 是刻意的：`read_file` + `search_files` 已经能组合出来，而真正的 grep 要处理正则编译失败、超时、二进制文件、上下文行、大小写、编码 —— 每一项都是一个「看起来能用、关键时刻给错答案」的坑。
- `read_file` / `edit_file` 先把 CRLF 归成 LF 再处理，写回时不改换行风格。

## 写操作审批（W7 / W8）

带 `needs_approval=True` 的工具（目前是三个文件写工具）在真正执行**之前**，服务端会挂起这次调用、通过 SSE 发一帧审批请求，等浏览器点「允许一次」或「拒绝」。

```
POST /v1/agent/chat   →  SSE: step_started → tool_call(write_file)
                      →  SSE: approval_request {approval_id, tool_call_id, tool_name, preview}
   用户点「允许一次」 →
POST /v1/agent/approvals/{approval_id}   {"decision": "allowed-once"}
                      →  SSE: tool_result → ... → agent_finished
```

几个关键点：

- **`ApprovalOutcome` 是闭集，且默认拒绝**：`Literal["allowed-once", "rejected", "cancelled", "unavailable"]`。只有 `allowed-once` 放行，其余一律当拒绝处理。客户端只能提交 `allowed-once` / `rejected` 两值 —— `cancelled` / `unavailable` 是服务端自己产生的状态，不接受外部指定。
- **超时 120 秒**（`DEFAULT_APPROVAL_TIMEOUT_S`）。到点没人理，按 `cancelled` 处理，记成「已取消」而不是「允许」—— 这个方向不能反。
- **流结束会取消所有还没答复的审批**（`approvals.cancel_all()`），所以关掉页面不会留下永远挂着的等待。
- **同时最多 64 张待审单**（`MAX_PENDING`）。超了抛 `ApprovalBrokerFull`，而不是排队 —— 一次对话同时挂 64 个写操作，先想想是不是循环跑飞了。
- **审批帧里不带参数副本**：只有 `tool_call_id`，前端按这个 id 从已经收到的 `tool_call` 帧里把参数找回来。一份数据只有一个来源。
- 前端审批卡（`web/src/features/chat/approval-card.tsx`）挂在**输入框上方**，不在消息流里 —— 消息可能已经滚出视野，而「现在有个东西在等你的决定」必须一直在看得到的地方。

### 为什么必须单 worker（这条限制是硬的）

待审表就是进程内的一个 `dict[str, asyncio.Future]`：

```python
self._pending: dict[str, asyncio.Future[ApprovalOutcome]] = {}
```

SSE 流和「点允许」那个 POST 之所以能对上，是因为它们是**同一个事件循环里的两个协程**，`Future.set_result()` 直接跨请求送达。多 worker 时两者可能落在不同进程，`Future` 根本不在一个地址空间 —— 审批**永远等不到答复，直到 120 秒超时被记成「已取消」**。用户的观感是「我明明点了允许，它说取消了」，而且只在别人机器上偶发。

所以现在有三道防线：

1. **`lab serve` 钉死单 worker**：`_build_uvicorn_config()` 的两条分支都显式传 `workers=1`。不传的话 uvicorn 的 `Config.load()` 会去读环境变量 `WEB_CONCURRENCY` —— 那就成了「看起来会生效、实际不生效」的陷阱。
2. **`lab doctor` 多一条「并发进程数」检查**：`WEB_CONCURRENCY` / `UVICORN_WORKERS` 大于 1 就报出来，并把「为什么不能多 worker」直接印在 fix 里。这条是**非阻断**的（`lab serve` 已经钉住了，不该因此拦启动）。
3. **审批 id 里带发电机器的 pid**：`approval_id` 形如 `<32 位 hex>-<pid>`。答复时如果发现这张单是**别的进程**发的，直接回 **409** 并说清「应用跑在多 worker 下，审批答复无法跨进程送达」，而不是静默返回 `applied: false`。静默返回是这条链路最初的样子，也是最糟的样子：前端只能干等超时。

反过来说：**如果你直接用 `uvicorn lab.api.main:app --workers 4` 启动**，第 1、2 道防线都管不到你，只有第 3 道会在你点允许时给你一个明确的 409。这是刻意的 —— 一旦发现自己在多 worker 下，唯一正确的动作是改回单 worker，而不是让审批「勉强能用」。

## Roadmap

### 已经做完的（不用再做）

- W1–W6：CLI → HTTP → 网关（重试/熔断/降级/成本）→ RAG 数据侧 → 混合检索与引用式问答 → 评测。
- W6.5：React 控制台、可选鉴权、自定义模型提供商、对话落库。
- W7：Agent 工具调用（决策轮非流式 + 总结轮流式）、7 个内置工具（`calculate` / `query_ticket_db` / `get_device_status` / `create_ticket` / `get_gateway_stats`，以及按需注册的 `search_knowledge` / `get_chunk_context`）、三道循环护栏、SSE 工具轨迹帧。
- W8：工作目录与六个文件工具、写操作审批、MCP 服务器（两种传输 + 五个接口 + doctor 检查）、`paths.py` 路径锚点、`lab serve` / `init` / `doctor` 三命令、前端产物与部署资产随 wheel 分发、CI 的 wheel job、单 worker 三道防线、Release 分发包。

### 有意不做（知道代价，选择接受）

| 不做 | 代价 | 为什么接受 |
|---|---|---|
| **工具结果 spill**（大结果落盘） | 超长工具结果被截断到 1200 字，模型可能看不到完整内容 | 落盘要处理生命周期、GC、路径与并发；截断 + 明确的省略标记在本地单用户场景够用 |
| **上下文压缩** | 长对话会顶到 `DEFAULT_TOKEN_BUDGET = 40_000` 然后停 | 压缩会静默改变模型看到的历史，出问题时无法复现。宁可停在预算上，让用户主动开新话题 |
| **OS 级沙箱**（bwrap / Landlock / Seatbelt） | 文件工具靠路径判断，挡不住「工作目录里有指向外部的链接」这类精心构造的路径 | 威胁模型是「模型手滑」不是「恶意程序」；跨三平台做真沙箱的成本远超收益 |
| **`edit_file` 模糊匹配** | 缩进差一个空格就 0 命中，只能重新读文件再来 | 模糊匹配会改到不该改的地方；错误信息里给当前内容哈希，重读一次就好 |
| **`grep_files`** | 模型没法一次拿到带上下文的正则匹配 | `read_file` + `search_files` 能组合出来，而 grep 的边界情况（二进制、超时、编码）是错误答案的温床 |
| **MCP `tools/list_changed`** | 改了服务器暴露的工具要重连才生效 | 需要服务端长连接通知与工具列表热替换，收益小于复杂度 |
| **审批超时可配** | 120 秒固定 | 可配意味着要解释、要前端同步、要测更多分支；本地场景 120 秒够 |
| **多 worker** | 单进程上限就是一次只能压满一个核 | 本地单用户应用不需要多 worker；真要并发靠 asyncio 就够，多 worker 换来的只有上面那堆坑 |
| **并行工具执行** | 同一轮里多个工具调用是串行的 | 串行才能保证写操作按模型想的顺序落地，且审批一次只问一件事 |
| **前端单元测试** | `web/` 只有 `tsc -b` + `oxlint` + `vite build` 三道静态检查 | 前端逻辑集中在少数几个文件，E2E 才是真正值钱的那层，而 E2E 的成本当前不划算 |

### 接下来可能会做

- **多模态**：图片输入进对话（`DashScope OCR` 那条路已经在 `rag/parsing/image.py` 里跑通了，缺的是对话侧的图像消息）。
- **深度研究**：多轮检索 + 中间笔记，把「找资料」和「写答案」拆成两个阶段。
- **工具结果 spill**：一旦真的开始处理大文件输出，上一条的取舍就会翻案。
- **会话日志回放**：把一次 Agent 会话的 SSE 帧全量落盘，用于复盘「模型当时到底看到了什么」。现在只能靠 `docs/progress.md` 里的手记。
- **MCP 工具级审批**：让 `kind="write"` 的 MCP 工具也走审批。前提是先有一套「从任意 JSON Schema 里认出路径参数」的约定，目前不做。

## 评测（W6）

120 条人工标注的评测集（事实 40 / 多跳 30 / 表格 25 / 无答案 25），三层分开测：检索、生成、配置实验。
**完整报告见 [`docs/rag-eval-report.md`](docs/rag-eval-report.md)**（含「哪里不行」那一节）。

| 指标 | 值 | 口径 |
|---|---|---|
| Retrieval Recall@5 | **0.9421** | 120 条题、95 条可答、gold 为人工标注的真实 chunk_id |
| MRR | **0.8794** | 第一名命中 gold 的平均倒数排名 |
| Faithfulness | **0.9890** | 90/91，含 20 条人工校准修正 |
| Abstain accuracy | **0.9583** | 115/120；口径 = 后端拒答 **或** 无引用 **或** 正文自陈无依据 |
| 精排代价 | **+15.3pp 换 21 倍延迟** | Recall@5 0.7895 → 0.9421，14 ms → 296 ms |

```bash
uv run python scripts/eval_retrieval.py   # 四模式检索基线 → eval/report_baseline.md
uv run python scripts/eval_generation.py  # 生成四指标 → eval/report_generation.md（约 580s / ¥0.014）
uv run python scripts/run_d4.py           # chunk_size × rerank × mode 12 组 → eval/report_experiments.md
```

三个必须一起讲的口径细节：

- **判官是自己写的 LLM-judge**：`temperature=0` + 双评（不一致记 `conflict`，不进分子分母）+ 资料顺序随机化。
  抽 20 条人工校准，一致 18 条；**偏差方向是过严不是过松**，所以真实值不低于表里这个数。
- **换了 chunk_size 就必须换尺子**。`chunk_id` 会重排，按 id 算的指标会**精确等于 0.000**而不是变差一点。
  `eval/README.md` 里有一节讲重映射。
- **这套数字不能当成线上流量的召回**：表格题做了 20 倍过采样（全库 1.5% 的表格切片占评测集 20.8%）。

## 测试与质量门禁

```bash
uv run pytest                    # 1925 个测试（unit 1593 / api 314 / integration 20）
uv run pytest --cov -q           # 带覆盖率；低于 60% 直接失败
bash scripts/check.sh            # ruff check + ruff format --check + mypy + pytest --cov（= CI 的 check job）
bash scripts/build_wheel.sh      # 打包 + 校验产物里的文件集合与源码树一致
uv run python scripts/verify_packaged_assets.py --expect-installed   # 装在 venv 里时校验部署资产
bash scripts/smoke_w3.sh         # 真实调用 DeepSeek 的全链路冒烟（不打桩）
```

- 覆盖率当前 **96%**（`src/lab` 8445 语句 / 323 未覆盖），门禁 `fail_under=60`。60 是防倒退的棘轮，不是质量刻度：定 90% 会逼出大量只调一行 getter 的假测试。
- **W8 新增的 `src/lab/app/*` + `paths.py` + `lab/__init__.py` 基本是 100% 覆盖**（929 条语句 / 2 条未覆盖，都在 `serve.py:324-325` 的退出兜底分支）：这几个模块的全部价值在于「出问题时会说人话」，覆盖不到的分支就是用户会撞上的那句没写。
- 测试按层分目录：`tests/unit`（不碰 HTTP）、`tests/api`（TestClient）、`tests/integration`（真实 httpx 传输层 + respx）。
- 单层调试用 `uv run pytest tests/unit --no-cov`，否则 1593 个测试会按整仓门槛判定而误红。
- HTTP 语义（超时映射、429/5xx 重试次数、SSE `[DONE]`、坏 JSON 修复）由 `tests/integration/test_http_semantics.py` 用 respx 覆盖，断言的是**真正发出去的请求体**，不是 mock 收到了什么。
- **前端不在 pytest 里**：只有一个 `web/` 目录，检查靠 `pnpm exec tsc -b` + `pnpm exec oxlint` + `vite build`，没有单元测试（见 [`web/README.md`](web/README.md) 的「质量与局限」）。
- **不依赖真机的测试要显式钉死环境**：`tests/unit/test_app_doctor.py` 的 `isolated` 夹具默认把 `docker_cli → None` / `daemon_running → False`，想测 Docker 路径的用例自己开 `True`。理由见下一节。

### CI 流水线（W3-D5 / W4-D6 / W8）

`.github/workflows/ci.yml`，四个 job：

| job | 步骤 | 失败意味着 |
|---|---|---|
| `check` | `uv sync --frozen` → ruff check → ruff format --check → mypy → pytest --cov | 代码不合规 / 类型错 / 测试红 / 覆盖率跌破 60% |
| `docker` | `docker build -t llm-gateway:ci .` + 打印镜像字节数（`needs: check`） | 干净机器上构建不出来（漏文件、`.dockerignore` 挡错东西） |
| `alembic + pgvector roundtrip` | 起 `pgvector/pgvector:pg16` service → `alembic upgrade head` → `scripts/db_smoke.sh`（`needs: check`） | 迁移写坏 / HNSW 建不出来 / 表结构与模型不一致 |
| `wheel` | 构建前端 → `scripts/build_wheel.sh` → 干净 venv 装 wheel → 起服务 → `/app/` 与静态资源都 200 → `verify_packaged_assets.py --expect-installed`（`needs: check`） | 装完 `/app/` 404 / 白屏 / 找不到 `compose.yaml` 或 `alembic/` |

几个刻意的选择：

- **`uv sync --frozen`**：lockfile 与 `pyproject.toml` 不一致时 CI 直接失败，绝不在流水线里偷偷解析新版本。
- **CI 不跑真实冒烟**：`scripts/smoke_w3.sh` 需要真实 `LLM_API_KEY`。放进 Actions 等于把密钥交给仓库设置，W3 的选择是「真实冒烟只在本机」——代价是 CI 覆盖不到真实上游链路，这个缺口写在 `docs/progress.md` 的「有意未做」里。
- **`scripts/check.sh` 与 CI 的 `check` job 跑同一套命令**：本地绿了 CI 就绿，避免「本地过 CI 挂」。W8 发现两边 ruff 范围曾不一致（本地 `src tests alembic scripts`、CI 只 `src tests`），已对齐并把理由写进 YAML 注释。
- **`wheel` job 的核心不是「构建成功」，是「装出来能用」**：`uv build` 在源码树里跑永远有全部文件，漏打包根本不报错。所以这个 job 一定要在干净 venv 里做**非 editable** 安装，然后真的发 HTTP 请求要 `/app/` 拿到 200 和一段 `<html>`。
- **镜像大小的两种口径**：W4 之后本机 `docker image inspect` 给 **485.1 MiB**（未压缩），`docker save | gzip -9` 给 **109.2 MiB**（压缩）。CI runner 用 containerd image store，`.Size` 报的是压缩后大小，所以日志里会明显小于本机数字——同一个镜像，报数字时必须说清口径。W4 增量主要是 PDF/Office 解析与数据库客户端：PyMuPDF 64 MB、psycopg 自带 libpq/OpenSSL 51 MB、SQLAlchemy 28 MB、lxml 12 MB。

#### 为什么测试要自己钉死 Docker 状态（W8 踩的坑）

CI 第一次跑 W8 的测试时红了一条：

```
assert result.passed is False        # 实际拿到 passed=True, detail='跳过（Docker 不可用）'
```

那条用例只 mock 了 `docker_cli` / `container_id` / `check_state`，**忘了 `daemon_running`**。而 `_check_database_connection()` 有四个前置分支（没有 compose → Docker 不可用 → 容器不存在 → 真去连），开发机 Docker 在跑走第 4 个，CI 上没有 Docker 走第 2 个。

**这条用例在开发机上永远是绿的**，CI 是它第一次真正跑。

修法不是给它补一行 mock（那只能救这一条），而是把夹具默认钉成「没有 Docker」：忘 mock 的用例默认走「跳过」分支，断言「不是失败」的会绿、断言「是失败」的会**红得明确**；想测 Docker 路径的必须显式写 `True`，一读就知道这条用例依赖什么。反过来的默认值会让忘 mock 的用例**悄悄走 Docker 路径**，看起来测了，其实测的是另一个分支。


### pre-commit

`.pre-commit-config.yaml`，`uv run pre-commit install` 之后每次 `git commit` 自动跑（约 2 秒）：

- `pre-commit-hooks`：行尾空格、文件末尾换行、YAML/TOML 语法、merge 冲突标记、大文件（>512 KB）、私钥
- `ruff check --fix` + `ruff format`（local hook，版本只写在 `pyproject.toml` + `uv.lock` 一处）
- `mypy src tests`（local hook，`pass_filenames: false`：只传改动文件会让 mypy 漏掉跨文件错误）

为什么 ruff 用 local hook 而不是 `ruff-pre-commit`：那样版本号会同时存在于 `pyproject.toml` 和 `.pre-commit-config.yaml` 两处，半年后必然漂移，出现「pre-commit 过了 CI 红」。

## 文档

| 文件 | 内容 |
|---|---|
| [`web/README.md`](web/README.md) | 前端：构建与开发、四页面、技术选型与代价、目录结构、质量与局限 |
| [`docs/progress.md`](docs/progress.md) | 逐日进度、每天的关键数字、取舍与「有意未做」清单、每周复盘 |
| [`docs/litellm-对照.md`](docs/litellm-对照.md) | 与 LiteLLM 的 13 条设计对照，每条都带 `文件:行号`（有脚本核验过） |
| [`docs/decisions-w4.md`](docs/decisions-w4.md) | W4 的 D1–D18 决策冻结：每条都写清取舍与代价，附翻案记录 |
| [`docs/rag-eval-report.md`](docs/rag-eval-report.md) | W6 评测总报告：五个数字、哪里行哪里不行、badcase 逐条定性、8 条已知局限 |
| [`docs/decisions-w5.md`](docs/decisions-w5.md) | W5 的 D1–D6：分词与 BM25、RRF、rerank、引用与拒答、多轮，各带实测数字 |
| [`docs/progress.md`](docs/progress.md) 的「W6.5 补」一节 | 自定义模型提供商：只写不读的密钥策略、provider id 即模型前缀、静默降级那次失败、两个真 bug |
| [`docs/progress.md`](docs/progress.md) 的「W6.5 补 3」一节 | 对话落库（两张表 / 五个接口 / 并发保存 bug 的两端修法）、显示的模型名为什么是假的、为什么只有问答页能选模型、界面收口 |
| [`web/DESIGN.md`](web/DESIGN.md) | 前端视觉约定：容器与宽度、字号、颜色 token、组件映射、开工前必读与验收门槛 |
| [`docs/release-notes-v0.2.0.md`](docs/release-notes-v0.2.0.md) | v0.2.0 发布说明：分发包怎么用、这一版有什么、为什么必须单 worker、已知限制 |

博客（复盘长文，写在仓库外的 `E:\learn\blog\`）：

| 编号 | 周 | 标题 |
|---|---|---|
| 02 | W1 | 《从 hello.py 到 llm-cli》 |
| 03 | W2 | 《从 CLI 到 HTTP：如何用 FastAPI 包住一个 LLM 内核》 |
| 04 | W3 | 《LLM 服务的成本核算与降级设计》 |
| 05 | W4 | 《把文档变成可检索的向量：一次 21 份真实文档的 RAG 数据链路》 |
| 06 | W5 | 《混合检索 + Rerank 到底提升了多少：一次 6 条查询的诚实记录》 |
| 07 | W6 | 《120 条评测集告诉我：这套 RAG 哪里行，哪里不行》 |
| 08 | W6.5 | 《把 1012 行调试页重写成 React 控制台，然后又给它加了一层模型路由》 |

编号是「周数 + 1」，01（W0）与 05（W4）之间存在一段历史缺口：05 是后补的，06 当时跳号发布，编号没有回头改（原委见 `E:\learn\W5-周记-2026-11-04.md` 收尾）。

## 常用命令

```bash
uv run pytest             # 1925 个测试
uv run pytest --cov       # 带覆盖率（门禁 60%）
bash scripts/check.sh     # ruff + format + mypy + pytest --cov 一条命令
bash scripts/build_wheel.sh   # 打包（前端 → 产物进包 → uv build → 校验文件集合）
uv run lab doctor         # 十二条环境检查（装在包外时用 lab doctor）
uv run lab serve          # 起服务（源码检出里数据落仓库 data/）
bash scripts/db_smoke.sh  # 迁移 + 表结构 + HNSW + 余弦 + 级联
bash scripts/api_smoke.sh # 上传 → 检索 端到端（离线 hash；配 EMBEDDING_API_KEY 后走真实向量）
bash scripts/page_smoke.sh # 调试页结构 + 两个端点
bash scripts/ask_page_smoke.sh # 问答卡片 + /v1/ask 拒答路径（零 token）
bash scripts/multiturn_smoke.sh # 三轮多轮对话（真模型，需要 key）
uv run python scripts/rerank_eval.py # 纯向量 / 混合 / 混合+精排 三列对照
uv run ruff check .       # 代码检查
uv run mypy src tests     # 类型检查

# 前端
cd web && pnpm exec tsc -b        # 类型检查（严格模式）
cd web && pnpm exec oxlint        # 必须恰好 10 warnings（第三方基线）
cd web && VITE_BASE=/app/ pnpm build
```

## 进度

| 周 | 内容 | 状态 |
|---|---|---|
| W0 | 环境 + 骨架 + 首次调用 | 完成 |
| W1 | 类型注解 / asyncio / 日志配置异常 / ruff+mypy+pytest / llm-cli | 完成 |
| W2 | FastAPI + SSE + 结构化输出 | 完成（D1–D6） |
| W3 | 重试熔断降级 + token 成本 + Docker + CI | 完成（D1–D6）→ M1 达成 |
| W4 | RAG 数据侧：pgvector / 解析 / 清洗 / 切片 / embedding / 检索接口 / 调试页 | **完成（D1–D6）→ P1-② 达成** |
| W5 | 检索侧：BM25 + RRF 混合检索 / qwen3-rerank 精排 / 引用与拒答 / 多轮改写 | **完成（D1–D6）→ P1-③ 达成** |
| W6 | 评测周：120 条评测集 / 检索与生成指标 / 12 组配置实验 / 修 2 个真实痛点 | **完成（D1–D6）→ P1 v1.0 达成** |
| W6.5 | Web UI：React 控制台重写 / 可选 Token 鉴权 / `/app` 静态挂载 / Docker 前端 stage / **流式对话记账** | **完成（D1–D6）** |
| W6.5 补 | 自定义模型提供商：运行期登记 OpenAI 兼容网关 / `provider id` 即模型前缀 / 密钥只写不读 / 每请求模型路由 | **完成** |
| W6.5 补 2 | 去掉 recharts：运行状态页两张图换成自绘 SVG，主 chunk 911 → 547 kB | **完成** |
| W6.5 补 3 | 对话落库（2 表 + 5 接口 + 并发锁）/ 检索问答显示真实模型名 / 多对话管理搬进侧栏 / 输入区按参考界面重做 | **完成** |
| W7 | **Agent**：Function Calling 协议层 / 工具注册表与 7 个内置工具 / 决策轮非流式 + 总结轮流式的循环 / 三道护栏（步数·预算·重复）/ `/v1/agent/chat` 的 SSE 工具轨迹帧 / 前端可折叠步骤 | **完成（D1–D5）** |
| W8-A | **变成能装的应用**：`paths.py` 路径锚点收敛 / 前端产物与部署资产随 wheel 分发 / `lab serve·init·doctor` 三命令 / `lab serve` 自拉 Compose / CI 加 wheel job | **完成（A1–A4）** |
| W8-B | **Agent 动手与可扩展**：工作目录三态 + 六个文件工具（六道防线）/ 写操作审批（审批卡 + 单 worker 三道防线）/ MCP 服务器（两种传输 + 五接口 + doctor 真连）/ Release 分发包与启动脚本 | **完成** |

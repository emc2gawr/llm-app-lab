# v0.2.0 — 第一个能下载下来直接跑的分发包

`llm-app-lab` 是一个本地 LLM 应用实验台：网关（OpenAI 兼容 API + 限流/熔断/配额）、检索与问答（向量 / BM25 / 混合 + 精排，强制引用）、Agent（工具调用 + 工作目录内读写文件 + 写操作审批 + MCP 服务器）、React 控制台。

这个版本的重点是**把它变成别人能装的东西**，而不只是「我这台机器上能跑」。

## 下载之后怎么用

下载 `llm-app-lab-0.2.0.zip`，解压到任意空目录：

```bash
unzip llm-app-lab-0.2.0.zip
cd llm-app-lab-0.2.0
bash start.sh
```

Windows（PowerShell）：

```powershell
Expand-Archive llm-app-lab-0.2.0.zip -DestinationPath .
cd llm-app-lab-0.2.0
.\start.ps1
```

脚本会：找一个 Python 3.11+ → 在旁边建 `.venv` → 装 wheel 和依赖 → `lab init`（建数据目录、写 `.env` 模板、跑迁移）→ `lab serve`（拉 Postgres 容器、起服务、开浏览器）。

第一次跑完它会停在这一步：**编辑 `<数据目录>/.env`，填 `LLM_API_KEY`**（地址在 `lab init` 的输出里，Linux 是 `~/.local/share/llm-app-lab/.env`）。填好再跑一次 `bash start.sh` 就是完整应用。

数据目录里没有数据库也能起：`bash start.sh --no-db`，只是对话历史和检索索引不可用。

## 这个版本里有什么

**W7 — Agent 能动手了**

`POST /v1/agent/chat` 走「决策轮非流式 + 总结轮流式」的循环，SSE 里带 `step_started` / `tool_call` / `tool_result` / `approval_request` / `agent_finished` 帧。5 个内置工具（`calculate`、`query_ticket_db`、`get_device_status`、`create_ticket`、`get_gateway_stats`）+ 2 个按需注册的检索工具。三道护栏：最多 6 步、4 万 token 预算、同一调用重复 2 次就停。

**W8 — 工作目录、文件工具、写审批、MCP**

- 工作目录三态（`unset` / `ok` / `missing`）：没配时**根本不注册**文件工具，目录被删了反而仍注册并明确报错 —— 工具凭空消失比报错难排查。
- 6 个文件工具，六道防线：路径先 `resolve()` 再判包含（不是字符串前缀匹配）、符号链接先看 `is_symlink()`、`stat.S_ISREG()` 挡 `/dev/zero`、1MB 上限**拒绝**而不是截断、2000 行上限明确写「还有 N 行未显示」、非 UTF-8 显式标注替换过。
- 写操作审批：`write_file` / `edit_file` / `delete_file` 一律先问人，审批卡挂在输入框上方，120 秒没人理就按「已取消」处理（不是放行）。
- MCP 服务器：stdio 与 Streamable HTTP 两种传输，工具自动以 `mcp__{服务器}__{工具}` 进工具列表。

**变成了能装的应用**

`pip install` 一个 wheel 就能用：前端产物、`compose.yaml`、`alembic/` 全部随包分发。三个命令 —— `lab init` / `lab serve` / `lab doctor`。路径锚点收敛到 `src/lab/paths.py` 一处：检出跑用仓库目录，装好的包用平台数据目录。

## 关于单 worker

写操作审批的待审表是**进程内的** `dict[str, asyncio.Future]`。SSE 流和用户的答复 POST 必须落在同一个进程，否则审批永远等不到答复，直到 120 秒超时被记成「已取消」。这个版本加了三道防线：

1. `lab serve` 的两条 uvicorn 配置分支都显式 `workers=1`（不写的话 uvicorn 的 `Config.load()` 会读 `WEB_CONCURRENCY` 环境变量覆盖掉）。
2. `lab doctor` 加了第十二条检查「并发进程数」，发现 `WEB_CONCURRENCY` / `UVICORN_WORKERS` > 1 就报出来（非阻断，因为 `lab serve` 已经钉住了）。
3. 审批 id 形如 `<32 位 hex>-<pid>`，跨进程答复回 **409** 并说明原因，而不是静默返回 `applied: false`。

直接用 `uvicorn lab.api.main:app --workers 4` 启动时只有第 3 道防线管得到你 —— 这是刻意的。

## 校验

- 1925 个测试全绿，2 skipped，覆盖率 96.18%
- CI 四个 job：`check`（ruff + mypy + pytest）/ `docker` / `alembic + pgvector roundtrip` / `wheel`（构建 → 干净 venv 装 → 起服务 → 真发 HTTP 请求验 `/app/` 200）
- 本包在 WSL Ubuntu（Python 3.14 + uv 0.13.5）与干净目录实测：解压 → `./start.sh` → 装 53 个依赖 → `lab init` → `lab serve` → `/healthz`、`/app/`、`/v1/models`、assets JS 全 200

## 已知限制

有意不做的事在 README 的 Roadmap 一节里连着「代价」和「为什么接受」一起写了，主要有：不做工具结果 spill、不做上下文压缩、不做 OS 级沙箱、`edit_file` 不做模糊匹配、MCP 不支持 `tools/list_changed`、审批超时固定 120 秒不可配、不做多 worker、不做并行工具执行。

外部依赖：**stdio 传输的 MCP 服务器需要 `npx` / `node`**；数据库用 Docker（`lab serve` 会自己 `docker compose up`）。

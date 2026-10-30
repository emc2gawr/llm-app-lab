# 进度表

> 每周日更新。规则：只写「可演示的东西」和「可量化的数字」，不写「学了什么」。
> 项目仓库：https://github.com/emc2gawr/llm-app-lab

---

## W0 · 环境与骨架（2026-10-26 完成）

| 项 | 结果 |
|---|---|
| WSL2 | Ubuntu 25.10，`VERSION 2`，distro 落在 `D:\WSL\Ubuntu` |
| 默认用户 | 由 `root` 改为 `dev`（`/etc/wsl.conf` 的 `[user] default=dev`） |
| interop | `appendWindowsPath = false`，避免 Windows 的 python.exe 遮蔽 WSL 命令 |
| Docker | Docker Desktop 已启动，WSL Integration 已接入 Ubuntu |
| 工具链 | uv 0.13.5 / git 2.55 / gh 2.103 / make + build-essential |
| Python | uv 独立 CPython **3.12.15**（系统 3.14 太新，W4 的 torch 生态跟不上） |
| API | DeepSeek 官方，模型 `deepseek-flash`（`thinking` 默认开启，必须显式关掉） |
| 仓库 | `emc2gawr/llm-app-lab`（private） + Profile 仓库 `emc2gawr/emc2gawr` |

### 首次调用基线（W3 成本核算的对照点）

```
prompt=11  completion=13  total=24
cache    : hit=0  miss=11
elapsed  : 640 ms
```

结论：中文约 1 字 ≈ 1 token；`thinking` 关掉后 completion 才是「回复本身」的量级。

---

## W1 · Python 工程化 + 异步（2026-10-30 完成）

| 天 | 任务 | 状态 | 产出 |
|---|---|---|---|
| D1 | 类型注解（`Optional`/`Union`/`Generic`/`Protocol`/`TypedDict`）+ 重构旧脚本 | 完成 | `src/lab/types_demo.py` |
| D2 | `asyncio`（create_task/gather/Semaphore/wait_for）+ httpx 并发 100 请求 benchmark | 完成 | 同步 6.00s vs 异步顺序 20.02s vs 并发×5 2.60s |
| D3 | 日志 + 配置 + 异常体系（`pydantic-settings` / `AppError` 层级 + 错误码） | 完成 | `src/lab/core/{config,errors,logging}.py` |
| D4 | uv + ruff + mypy + pytest（含 `pytest-asyncio`） | 完成 | 工具链全绿，44 个测试 |
| D5 | **主任务**：`llm-cli`（多 provider / 超时 / 指数退避重试 / token 统计 / 成本） | 完成 | `uv run llm-cli chat "..."`（DeepSeek 实测） |
| D6 | 复盘 + 博客《从 hello.py 到 llm-cli》 | 完成 | `E:\learn\blog\02-hello-to-llm-cli.md` |

### W1 周验收

- [x] `llm-cli` 可运行：DeepSeek 真实调用成功；OpenAI 兼容 provider 与 MockProvider 可切换（第三家真实 key 待补）
- [x] `pytest` 44 个测试（正常 / 超时 / 重试 / fallback / 成本 / CLI）
- [x] `ruff check` 与 `mypy` 零错误
- [x] 1 篇博客（W1 复盘）

### W1 关键数字

| 指标 | 数值 |
|---|---|
| 测试数量 | 44 |
| 源文件 mypy 检查 | 29 个文件零错误 |
| `llm-cli` 单次调用 | tokens=25，cost=$0.000020，latency≈1.5s |
| 重试策略 | 3 次，0.5s/1s 指数退避 + jitter |
| fallback | 顺序 fallback + 失败 3 次冷却 60s |

---

## W2 · FastAPI + SSE + 结构化输出（D1–D5 完成，D6 待做）

| 天 | 任务 | 状态 | 产出 |
|---|---|---|---|
| D1 | FastAPI 骨架 + `/healthz` + `POST /v1/chat/completions`（非流式） | 完成 | `src/lab/api/{__init__,main,schemas,deps,errors}.py` |
| D2 | 核心层流式 + SSE 端点 + 心跳/断连/超时加固 | 完成 | `BaseProvider.complete_stream`、`LLMClient.stream`、`ClosingStreamingResponse` |
| D3 | `POST /v1/extract`：Pydantic 动态 Schema + JSON mode + `json-repair` 重试 | 完成 | 支持嵌套 object / object 数组，最多 3 次纠错 |
| D4 | 统一错误体 + 请求 ID + 访问日志 + CORS | 完成 | `middleware.py`、`errors.py`、`create_app(cors_origins=...)` |
| D5 | 打字机页面 + 集成测试 + README/进度文档 | 完成 | `api/page.py`、`tests/test_api_integration.py`、`README.md` |
| D6 | 复盘 + 博客《从 CLI 到 HTTP：如何用 FastAPI 包住一个 LLM 内核》 | 待做 | — |

### W2 当前验收

- [x] `GET /healthz` 返回 `{"status":"ok","service":"llm-app-lab","version":"0.2.0"}`
- [x] `POST /v1/chat/completions` 非流式返回 OpenAI 兼容结构
- [x] `stream=true` 返回 `text/event-stream`，逐块 `data: {...}`，最后 `data: [DONE]`
- [x] 流式支持心跳 `: ping`、客户端断连关闭上游、读超时映射
- [x] `POST /v1/extract` 按 JSON Schema 抽取，支持 `json-repair` 和最多 3 次纠错重试
- [x] 统一错误体包含 `code` / `message` / `request_id` / `detail`，响应带 `X-Request-ID`
- [x] 访问日志记录 method/path/status/latency/request_id，CORS 可配置
- [x] `GET /` 返回单页打字机页面，浏览器实测可见流式输出
- [x] 80 个测试全绿，`ruff` / `mypy` 零错误
- [ ] D6 复盘与博客

### W2 关键数字

| 指标 | 数值 |
|---|---|
| 测试数量 | 80（W1 44 + W2 新增 36） |
| W2 API 源文件 | 7 个（约 1,035 行） |
| W2 测试文件 | 7 个（约 1,078 行） |
| W2 commit | 8 个 |
| 非流式真实调用 | prompt=8 / completion=35 / total=43 / cost=$0.0000444 |
| 结构化抽取真实调用 | prompt=185 / completion=27 / total=212 / cost=$0.0000879 |
| 流式首包验证 | 真实 uvicorn + `curl -N`，返回逐块 `data:` + `[DONE]` |
| 浏览器验收 | Playwright 点击发送，页面显示完整回复，请求耗时约 963ms |

---

## 每周复盘

> 模板见 `02-12周学习路径与方法.md` 1.5 节。新的放最上面。

## W2 半周复盘（2026-10-30）
- 本周交付：FastAPI HTTP 服务（`/healthz` / `/v1/chat/completions` / `/v1/extract` / SSE / 统一错误体 / 请求 ID / 访问日志 / 打字机页面），80 个测试全绿
- 简历新增的一句话：把 CLI 的 LLM 内核封装成 FastAPI 服务，支持 SSE 流式、结构化抽取、请求 ID 与统一错误体，80 个测试覆盖核心路径
- 最大的卡点及解决方式：SSE 客户端断开后上游仍继续生成 → 用 `ClosingStreamingResponse` 在 `finally` 关闭上游，并用 `: ping` 心跳防网关超时
- 一个 badcase / 失败模式：模型输出带尾逗号 / Markdown → `json-repair` 修复 + 最多 3 次 schema 纠错重试
- 一个量化数字：80 个测试全绿；非流式真实调用 43 tokens / $0.0000444
- 下周第一件事：完成 D6 复盘与博客，然后进入 W3 网关能力

## W1 复盘（2026-10-30）
- 本周交付：`llm-cli` 0.1（provider 抽象 / 重试 / fallback / 成本 / CLI），44 个测试全绿
- 简历新增的一句话：实现了一个多 provider LLM CLI，支持超时重试、故障切换与按 token 成本核算，44 个单测覆盖核心路径
- 最大的卡点及解决方式：`openai/deepseek-flash` 能调通但算不出成本 → 发现 model 前缀同时是路由键和计价键，改用 `deepseek/deepseek-flash`
- 一个 badcase / 失败模式：SSL `UNEXPECTED_EOF_WHILE_READING`（代理瞬断）→ 新增 `ProviderConnectionError` 并加入重试白名单
- 一个量化数字：一次 25 token 的调用成本 $0.000020；44 个测试全绿
- 下周第一件事：W2 用 FastAPI 把 `LLMClient` 包成 `/v1/chat/completions`，加 SSE 流式

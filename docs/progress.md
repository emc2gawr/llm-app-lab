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

## W2 · FastAPI + SSE + 结构化输出（D1–D6 完成）

| 天 | 任务 | 状态 | 产出 |
|---|---|---|---|
| D1 | FastAPI 骨架 + `/healthz` + `POST /v1/chat/completions`（非流式） | 完成 | `src/lab/api/{__init__,main,schemas,deps,errors}.py` |
| D2 | 核心层流式 + SSE 端点 + 心跳/断连/超时加固 | 完成 | `BaseProvider.complete_stream`、`LLMClient.stream`、`ClosingStreamingResponse` |
| D3 | `POST /v1/extract`：Pydantic 动态 Schema + JSON mode + `json-repair` 重试 | 完成 | 支持嵌套 object / object 数组，最多 3 次纠错 |
| D4 | 统一错误体 + 请求 ID + 访问日志 + CORS | 完成 | `middleware.py`、`errors.py`、`create_app(cors_origins=...)` |
| D5 | 打字机页面 + 集成测试 + README/进度文档 | 完成 | `api/page.py`、`tests/test_api_integration.py`、`README.md` |
| D6 | 复盘 + 博客《从 CLI 到 HTTP：如何用 FastAPI 包住一个 LLM 内核》 | 完成 | `E:\learn\blog\03-cli-to-http.md` |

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
- [x] D6 复盘与博客（`E:\learn\blog\03-cli-to-http.md`，354 行）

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

## W3 · 可靠性与可观测（D1–D6 完成）

| 天 | 任务 | 状态 | 产出 |
|---|---|---|---|
| D1 | 熔断器 + 并发闸门 + 拆分连接/读超时 | 完成 | `core/resilience.py` 230 行（三态 `CLOSED→OPEN→HALF_OPEN`，连续 3 次失败进 OPEN，冷却 30s，半开只放 1 个探针）；`ConcurrencyGate(max_concurrency=8, acquire_timeout=5.0)` 超时抛 `ConcurrencyLimitError`（刻意不继承 `ProviderError`，不占重试配额）；`CONNECT_TIMEOUT_S=5` / `READ_TIMEOUT_S` 未设时回退 `TIMEOUT_S=30`。commit `6cbda3b`（8 files +572/-37） |
| D2 | 用量账本 + Prometheus 指标 + JSON 日志 | 完成 | `core/usage.py` 167 行（deque 保留最近 1000 条 + 累计 + by_model + `threading.Lock`）；`core/metrics.py` 192 行（手写 text exposition：counter / histogram 12 桶 5ms–30s / gauge）；`logging.py` 99 行加 `JsonFormatter`。commit `7f55ca1`（11 files +963/-30） |
| D3 | 测试分层 + 覆盖率门禁 + HTTP 语义测试 | 完成 | tests 拆成 `unit/`(75) + `api/`(29) + `integration/`(20)；`pytest-cov` + `fail_under=60` + `scripts/check.sh`；`respx` 补 16 个传输层语义测试（超时/429/5xx/400/SSE/坏 JSON）；`scripts/smoke_w3.sh` 六步冒烟（含 `/metrics`、`/admin/usage`、JSON 日志字段）；版本号统一 `0.2.0` 并由 `tests/unit/test_version.py` 守护。commit `71e0503`（34 files +1115/-219） |
| D4 | Docker 多阶段构建 + compose（app + pg + redis） | 完成 | `Dockerfile` 多阶段（`python:3.12-slim` + uv `--frozen --no-editable` + 非 root uid 10001）、`.dockerignore`（挡 `.env`/`.venv`/`.git`）、`compose.yaml`（app + `pgvector/pgvector:pg16` + `redis:7-alpine`，三者 healthcheck + `depends_on: service_healthy`）、`scripts/compose_smoke.sh` 六步断言。镜像 **1603.4 MiB → 227.9 MiB（-85.8%）** |
| D5 | CI（ruff + mypy + pytest + 覆盖率）+ pre-commit | 完成 | `.github/workflows/ci.yml` 两个 job（`check`：`uv sync --frozen` → ruff → ruff format --check → mypy → pytest --cov；`docker`：build + 打印镜像字节数，`needs: check`）、`.pre-commit-config.yaml` 10 个 hook（6 个通用 + ruff ×2 + mypy）、`scripts/check.sh` 与 CI 的 check job 命令一致；9 个存量文件格式化单独一次 `style:` 提交。commits `509ae51`(style) / `2a69070`(ci) / `9b208de`(hermetic fix)；CI run `41216959432` 两个 job 全绿 |
| D6 | 复盘 + 博客《LLM 服务的成本核算与降级设计》 | 完成 | `E:\learn\blog\04-cost-and-fallback-design.md`（W3 复盘长文：成本链路 / 可观测 / 三类失败三套手段 / 上 CI 后发现的三个问题）；`docs/progress.md` 补 W3 周复盘与 M1 验收；仓库整理（72 个跟踪文件，无临时脚本残留，README 加状态行、文档索引与演示截图）；周记 `E:\learn\W3-周记-2026-10-31.md`；收尾把演示页扩成 M1 四 tab（`src/lab/api/page.py` 104 → 637 行）并新增 `GET /admin/resilience`（熔断器 `snapshot()` 此前零调用方），测试 124 → 127、覆盖率 93.31% → 93.66% |

### W3 当前验收

- [x] 下游连续失败后熔断，冷却期内直接快速失败，冷却结束只放一个探针请求（`tests/unit/test_resilience.py` 12 例）
- [x] 并发闸门：`MAX_CONCURRENCY=8` 打满后排队，`QUEUE_TIMEOUT_S=5` 超时返回 503，且不占用重试配额（不继承 `ProviderError`）
- [x] 连接超时与读超时分离，`READ_TIMEOUT_S` 未设时回退 `TIMEOUT_S=30`（W1/W2 调用契约不变）
- [x] `/metrics` 暴露 3 个指标：`requests_total`(counter) / `request_duration_seconds`(histogram, 12 桶) / `in_flight_requests`(gauge)，严格 Prometheus text 格式
- [x] `/admin/usage` 返回累计 tokens、cost、按 model 分组；账本保留最近 1000 条，写入用锁保护
- [x] JSON 日志含 `request_id` / `path` / `status` / `duration_ms`，与 `X-Request-ID` 一致
- [x] `/admin/resilience` 暴露熔断器状态 / 并发占用 / 两档超时（演示页「运行状态」卡的数据源；`CircuitBreaker.snapshot()` 此前在 `src` 里零调用方）
- [x] 测试按目录分层（unit / api / integration），只搬不改：**127 个测试全绿**（unit 75 / api 32 / integration 20）
- [x] 覆盖率 **93.66%**（`src/lab` 1215 语句 / 77 未覆盖），门禁 `fail_under=60`，实测 `--cov-fail-under=99` 会红
- [x] `docker compose up -d --build` 一键起 app + postgres(pgvector) + redis，三者 healthy，`bash scripts/compose_smoke.sh` → `COMPOSE SMOKE OK`（含：镜像里无 `.env`、app uid=10001、pgvector 0.8.7 可用、redis PONG、真实对话 total_tokens>0）
- [x] CI 绿：`.github/workflows/ci.yml` 的 `check` + `docker` 两个 job 在 GitHub runner 上跑过（本地 `scripts/check.sh` 跑同一套命令）
- [x] D6 复盘：博客《LLM 服务的成本核算与降级设计》+ 本文件 W3 周复盘 + 仓库整理

### M1 验收（W3 收口）

- [x] `docker compose up -d --build` 一键起三个服务（`scripts/compose_smoke.sh` → `COMPOSE SMOKE OK`）
- [x] CI 绿：`.github/workflows/ci.yml` 的 `check`（ruff + format + mypy + pytest --cov）与 `docker build` 两个 job
- [x] 可演示：`curl -N` 流式（SSE 含 `[DONE]`）+ 打字机页面（`/`，用 Playwright 真跑一次：输入提示词 → 逐字渲染 → 按钮变「完成」，截图存 `docs/screenshots/sse-demo.png` 并在 README「演示」节引用）+ JSON 访问日志与 `/metrics` 采样（见 README）；收尾把演示页扩成四 tab（对话 / 抽取 / 运行状态 / M1 验收对照），三张截图 `docs/screenshots/{sse-demo,demo-ops,demo-m1}.png`，Playwright 实跑全程 0 console error

### W3 关键数字

| 指标 | 数值 |
|---|---|
| 测试数量 | 127（W2 80 → W3 新增 47） |
| 覆盖率 | 93.66%（1215 语句 / 77 未覆盖；W1 三个教学脚本已 omit：141 语句） |
| 源码规模 | 30 文件 3,789 行（D6 演示页 104 → 637 行） |
| 测试规模 | 26 文件 2,972 行 |
| 全量测试耗时 | 1.51s（W3-D2 加覆盖率后 1.34s；覆盖率额外开销 +0.58s） |
| 熔断参数 | 连续 3 次失败 → OPEN，冷却 30s，半开只放 1 个探针 |
| 并发闸门 | `MAX_CONCURRENCY=8`，排队 `QUEUE_TIMEOUT_S=5`，超时 503 |
| 超时 | `CONNECT_TIMEOUT_S=5` / `READ_TIMEOUT_S`（回退 `TIMEOUT_S=30`） |
| 延迟直方图桶 | 12 档：0.005 / 0.01 / 0.025 / 0.05 / 0.1 / 0.25 / 0.5 / 1 / 2.5 / 5 / 10 / 30 秒 |
| 账本容量 | 最近 1,000 条（`deque(maxlen=1000)`）+ 全量累计 |
| 非流式真实调用 | prompt=8 / completion=34 / total=42 / cost=$0.0000432 |
| 结构化抽取真实调用 | prompt=154 / completion=18 / total=172 / cost=$0.0000678 |
| 镜像大小（最终） | 227.9 MiB（7 层；`python:3.12-slim` 基础层 169.1 MiB + `.venv` 48.1 MB） |
| 镜像大小（对照组） | `python:3.12` 全量 + 单阶段 pip：1603.4 MiB；slim + 无 `.dockerignore`：441.3 MiB；slim + 单阶段 pip：244.8 MiB |
| compose 依赖版本 | postgres 16.15（pgvector 0.8.7 可用）/ redis 7-alpine |
| CI 耗时（GitHub runner, ubuntu-latest） | check job 15s、docker build job 17s（首跑含依赖安装 50s） |
| pre-commit 全量耗时 | 约 2s（10 个 hook，含 mypy 3s 级）/ 只跑改动文件约 1s |
| CI 打印的镜像大小 | 54.2 MiB（**压缩后**，runner 用 containerd store）；本机 `inspect` 227.9 MiB（**未压缩**，overlayfs）。同一镜像，本机 `docker save \| gzip` = 56.4 MB，与 CI 的 56.8 MB 相差 0.7% |

> 真实调用的 token 数是单次采样：`prompt` 固定（同一段提示词），`completion` 随模型输出长度波动（实测 33–35），所以 `cost` 也会有 $0.000042–$0.000044 的浮动。要稳定数字得固定 `temperature=0` + `max_tokens`，W3 没做，留 W4 对账时一起处理。

### W3 有意未做（写清原因，避免「假装完成」）

- **100 QPS 压测返回 429**（`03-…` 文档 `:168` 的要求）不在 W3 范围。W3 的并发闸门只保证「不把下游打爆」；真正的限额压测需要多进程客户端 + 明确的限流阈值，计划 **M5** 用 locust 做，届时连同 `/metrics` 的 P95 一起验证。
- ~~**9 个存量文件 `ruff format --check` 不通过**~~：D5 已用单独一次 `style: apply ruff format` 提交修掉（3 个 src + 6 个 tests，+54/-31），从此 `ruff format --check` 进 CI 与 `scripts/check.sh`。
- **流式请求不记 token / 成本**：SSE 的 usage 目前只在非流式路径统计，流式需要 provider 在最后一个 chunk 回传 usage，留到 W4 随真实账单核对一起补。

### W3-D3 小结（2026-10-31）

**交付**：五个模块全部落地并推送（commit `71e0503`，34 files +1115/-219，`src/` 零改动——D3 只动测试、脚本、文档、配置）。

| 模块 | 动作 | 结果 |
|---|---|---|
| D3-1 | 扁平 `tests/` 按层拆分 | `unit/` 15 文件 75 例、`api/` 6 文件 29 例、`integration/` 2 文件 20 例，总数 107 → 124（D6 追加演示页 3 例后为 127） |
| D3-2 | 装 `pytest-cov` + 覆盖率棘轮 | 基线 82%（含教学脚本）→ omit 三个只能手动跑的脚本后 **93.31%**；门槛 `fail_under=60`，设在 `scripts/check.sh` 而非 `addopts` |
| D3-3 | 装 `respx` 补传输层语义 | 新增 16 例：请求线格式 / 异常映射+重试次数 / SSE 边界；`providers/base.py` 与 `openai_compat.py` 覆盖率 84%→**100%** |
| D3-4 | 文档三件套 | `docs/progress.md` +50 行、`README.md` +104/-10 行、新增 `docs/litellm-对照.md` 83 行（13 条对照全部带 `文件:行号`，脚本核验 30/30 命中） |
| D3-5 | 收口 | 新增 `scripts/smoke_w3.sh` 191 行六步断言；`.gitignore` 挡掉 `.coverage`；版本号三处对齐并加测试守护 |

**三个取舍（都有代价，讲清不装作没有）**：
1. **目录分层而不是 pytest marker**：marker 只做「收集后 deselect」，import 期副作用仍会发生；目录分层连 import 一起隔离，且 conftest 作用域天然等于目录。代价是文件移动后查历史要 `git log --follow`。
2. **60% 是防倒退棘轮，不是质量刻度**：现在实测 93.66%，定 90% 会逼 W4 为新模块的裸分支写假测试；60% 的语义是「不许某个新模块整块无测」。真要衡量测试有效性得看 mutation score。
3. **`respx` 只替换 transport，不替换客户端**：真实 `httpx.Client`、超时、流式、`raise_for_status` 都参与，才测得出「真的发出去了什么」。为此把原来的 autouse `_patch_httpx` 改成显式 `client_with` 夹具——原来的 autouse 会连坐新测试，让它们全绿但什么都没验证。

**三个遗留（已写进「有意未做」）**：D4 Docker / D5 CI+pre-commit（含 9 个存量文件的 `style:` 提交）/ D6 复盘与博客；流式请求仍不记 token 成本；100 QPS 限流压测留 M5 用 locust。

**学到的一条**：文档里的 `文件:行号` 会烂。写了 38 条引用，脚本核验当场抓出 4 处错误（`api/main.py:291`→`:288`、`registry.py:3`→`:24`、`router.py:3`→`:48`、`metrics.py` 190→192 行）——要么带校验脚本，要么别写行号。

### W3-D5 小结（2026-10-31）

**交付**：三条 commit —— `509ae51`（`style:` 9 个存量文件格式化，+54/-31）、`2a69070`（CI 流水线 + pre-commit + 文档，7 files +264/-9）、`9b208de`（hermetic 修复，2 files +39）。

| 模块 | 动作 | 结果 |
|---|---|---|
| D5-1 | 9 个存量文件跑 `ruff format` | 单独一条 `style:` 提交，避免功能 diff 里混格式噪音；124 测试不变 |
| D5-2 | `.github/workflows/ci.yml` | 两个 job：`check`（`uv sync --frozen` → ruff → ruff format --check → mypy → pytest --cov，15s）+ `docker`（build + 打印字节数，17s，`needs: check`） |
| D5-3 | `.pre-commit-config.yaml` | 10 个 hook，首次 commit 前自动跑（约 2s） |
| D5-4 | **CI 首跑就抓到真实缺陷** | run `41216789510` 红：8 个测试 `ValidationError: LLM_API_KEY Field required` |
| D5-5 | 修 hermetic 问题 | `tests/conftest.py` import 期 `os.environ.setdefault("LLM_API_KEY", "sk-test-hermetic")`；run `41216959432` 两个 job 全绿 |

**CI 首跑抓到的问题（这是 D5 最大的收获，比"加了个 yml"重要得多）**：
测试悄悄依赖了开发机上的 `.env`。`Settings` 的 `env_file` 指向仓库根 `.env`，而 `.env` 是 gitignore 的——本地有文件所以 124 个测试全绿，干净机器上 8 个测试直接炸在 pydantic 校验。这不是 CI 配错，是测试不 hermetic：**它验证的是"我的机器 + 我的凭据"**。
修法是在 import 期 `setdefault` 一个假 key（不是 fixture：`get_settings()` 有 `lru_cache`，模块级构造可能早于 fixture）。用 `setdefault` 而不是赋值，是为了让 CI 或临时指向别的 base_url 的显式环境变量仍然优先。
**证明**：同一台机器、清掉 `LLM_API_KEY` 并把 `.env` 移走 —— 修前 8 failed，修后 8 passed；全量 124 passed / 93.31%，有 `.env` 和无 `.env` 两个场景都是（D6 追加演示页 3 例后为 127 passed / 93.66%）。

**连带修的**：多了一个 `tests/conftest.py` 之后，它与 `tests/integration/conftest.py` 同名，mypy 报 `Duplicate module named "conftest"`。`[tool.mypy]` 加 `mypy_path="src"` + `explicit_package_bases` + `namespace_packages`，按路径推模块名（`tests.conftest` vs `tests.integration.conftest`），`lab.*` 仍能解析；检查文件数 54 → 55。

**三个取舍**：
1. **ruff/mypy 用 local hook 而不是 `ruff-pre-commit`**：版本只写在 `pyproject.toml` + `uv.lock` 一处。用 `rev: vX.Y.Z` 会多出第二处版本号，半年后必然漂移，出现"pre-commit 过了 CI 红"。
2. **CI 不跑真实冒烟**：`scripts/smoke_w3.sh` 需要真实 `LLM_API_KEY`，放进 Actions 等于把密钥交给仓库设置。代价是 CI 覆盖不到真实上游链路——这个缺口明确写在「有意未做」里，不假装没有。
3. **`scripts/check.sh` 与 CI 的 check job 逐条对齐**：本地绿 = CI 绿。代价是本地多花 1.5s 跑覆盖率。

**学到的一条（测量口径）**：CI 日志里打的镜像大小是 **54.2 MiB**，README 里写的是 **227.9 MiB**，差 4 倍。原因是 GitHub runner 用 containerd image store，`docker image inspect .Size` 报**压缩后**总大小；本机 overlayfs 报**未压缩**。本机 `docker save | gzip` = 56.4 MB，与 CI 的 56.8 MB 相差 0.7%，可以对上。同一个镜像，两种口径——写数字时必须说清是哪种，否则过半年自己都以为是回归。

**遗留**：仓库是 private，README 挂不了 GitHub Actions 徽章（写的是 run id）；GitHub 已在告警 `actions/checkout@v4` / `astral-sh/setup-uv@v6` 用的 Node 20 将于 2027 年下线，届时需升 v5/v7；CI 只跑 ubuntu-latest，没有 Windows/macOS 矩阵（WSL2 是开发环境，但项目目标平台是 Linux 容器）。
### W3-D6 小结（2026-10-31）

**交付**：博客 `04-cost-and-fallback-design.md`（W3 复盘长文）、`docs/progress.md` 的 W3 周复盘与 M1 验收、仓库整理。

**仓库整理做了什么（都是能验证的动作，不是"感觉干净了"）**：
- `git ls-files` 72 个文件，`grep -E 'tmp|debug|scratch|a0[0-9]|out[0-9]'` 命中 0 —— 没有调试脚本混进仓库（W1–W3 的所有临时脚本都在仓库外的 `E:\learn\_w3_*`）。
- `grep -rn 'TODO|FIXME|XXX' src tests scripts docs README.md` 命中 0。
- README 顶部加状态行（测试数 / 覆盖率 / CI / compose / 镜像大小），加「文档」索引表；进度表 W3 改为「完成（D1–D6）→ M1 达成」。
- 缓存目录（`.venv`/`.mypy_cache`/`.pytest_cache`/`.ruff_cache`/`.coverage`）全在 `.gitignore` 里，`git status` 干净。

**W3 一页数字**：127 测试（unit 75 / api 32 / integration 20）、93.66% 覆盖率、W3 共 12 条 commit（`git log --oneline 6cbda3b^..HEAD`；分块 D1 `6cbda3b` / D2 `7f55ca1` / D3 `71e0503`+`2e097a7` / D4 `308fc3e` / D5 `509ae51`+`2a69070`+`9b208de`+`636ec08` / D6 `3034c13`+`cefde85`+本条）、镜像 227.9 MiB、CI 两个 job 全绿。

**D6 的取舍**：博客写在仓库外（`E:\learn\blog\`），不进代码仓库。理由：博客是个人输出，和代码的发布节奏不同；代价是仓库里没有它的版本历史，只在 `progress.md` 里留下路径引用。

## W4 · RAG 数据侧（D1–D6 完成 → P1-② 达成）

> 收口 commit `44f689e`（第 46 条）。10 条 commit，`b283a0e` → `44f689e`。

| 天 | 任务 | 状态 | 产出 |
|---|---|---|---|
| 开工前 | **决策冻结（M0）** | 完成 | `docs/decisions-w4.md` 的 D1–D9 在写第一行代码前定死：切片 400/60 token、标题驱动切分、`text-embedding-v3` 1024 维、HNSW `m=16/ef_construction=64`、四张表、向量进库原文件进磁盘。理由：这几个参数一旦灌完数据就极难改 |
| D1 | pgvector schema + alembic + 异步 session | 完成 | `w4_0001`；`chunks.embedding` 落地 `vector(1024)`，`ix_chunks_embedding_hnsw` 的 `pg_index.indisvalid/indisready` 都为真；`scripts/db_smoke.sh` 六步 PASS、往返 61ms；新依赖 sqlalchemy 2.1.6 / alembic 1.20.1 / psycopg 3.3.7 / pgvector 0.5.1，镜像 239MB → 355MB |
| D2 | PDF / Office / 图片解析成同一个模型 | 完成 | `rag/parsing/` 865 行；PyMuPDF 1.28 钉 `>=1.26,<2`；Office 三件套页码语义与 OCR 选型写在 D10/D12；**解析阶段不清洗**（脏数据留给 D3，见 D11） |
| D3 | 清洗 + `chunk.kind` | 完成 | `rag/cleaning/` 626 行，四条规则四条代价（D13）；`w4_0002` 把 `kind`（text/table/notes）落成 CHECK |
| D4 | 标题驱动切分 + 句末重叠 | 完成 | `rag/chunking/` 567 行；三级优先级：标题层级 → 段落/句子边界 → 硬切且向前找句号；**表格整体独立成块**，表头复制进每个表格块 |
| D5 | 批量 embedding + 缓存 + pgvector 写入 | 完成 | `rag/embedding/` 427 行；`EMBEDDING_BATCH_SIZE=10` 是 DashScope 硬上限；索引幂等与向量复用见 D15（第二次全量灌 0 新增 / 21 跳过） |
| D6 上半 | `POST /v1/documents` + `GET /v1/search` | 完成 | `7161bbd`；上传 201 新建 / 200 幂等；检索返回带页码溯源的 Top-K |
| D6 下半 | 检索调试页（第五个 tab） | 完成 | `b293188`；`page.py` 加到五 tab：选文件 → 上传入库 → 查询 → 结果卡片（文件名/页码/章节/kind/distance/score + 命中词高亮）；无外部依赖、离线可用（D17） |

### W4 收口自查

| 课程交付物 | 实测 |
|---|---|
| 全链路可跑 | `POST /v1/documents` → 解析 → 清洗 → 切片 → 向量化 → 入库；`GET /v1/search` 返回带溯源 Top-K。`scripts/api_smoke.sh` 六步 + `scripts/page_smoke.sh` 全绿 |
| 真实文档 ≥15 份 | **21 份**：PDF 11（arXiv 英文 5 + 央行货币政策报告中文 6）/ Word 5 / PPT 5，合计 **633 页、905,036 字符** |
| 元数据完整到页码 | `chunks.page` NOT NULL + `CHECK (page >= 1)`；`chunks.section` 存 heading_path；`meta` 里还有 `page_end` / `block_numbers` / `oversized` / `reasons` |
| 检索调试界面 | `/` 第五个 tab，离线可用 |

**数字快照**：1587 个切片（`text 1524 / notes 39 / table 24`）、0 空向量、0 维度不符、全量入库幂等、HNSW `vector_cosine_ops`。

### W4-D18：从 hash 替身换成真实向量（2026-11-04，这是 W4 最重要的一天）

`hash` 替身只能证明「管道通」，语义质量必须用真模型验。拿到 DashScope key 后做了一次全量重灌 + 前后对照：

| 指标 | 实测 |
|---|---|
| 批次 | `EMBEDDING_BATCH_SIZE=10`（硬上限）→ **166 次请求** |
| tokens | **337,128**（≈212 token/切片） |
| 单批延迟 | p50 **494ms** / 平均 495ms / 最慢 784ms |
| 全量耗时 | **92.2s**（单进程串行，≈17 切片/秒） |
| 成本 | 337,128 × ¥0.5/百万 = **≈¥0.17** |
| 限流余量 | 实测 ~108 请求/分、~220k token/分，远低于 1800 RPM / 1.2M TPM |

同一批 6 条 query 走生产 `search_chunks`，top-1 平均余弦距离 **0.896 → 0.391**（区间 0.884–0.906 → 0.315–0.429）；文件级命中 **0/6 → 5/6**。hash 向量的距离全挤在 0.88–0.91，等于在 1587 条里随机抽。

第 4 条（「住房公积金的缴存比例怎么定」落到央行报告的贷款利率表）是**主题相邻但没答到**——这类失败在 W4 里无解，要等 W5 的 rerank 和 W6 的评测集才治得好。这条 badcase 的价值在于：它是「检索本身没错、但答案不对」的第一例。

**三条口径（写进约定）**：① W4 验收数字一律用真实向量，`hash` 只保留「无 key 时跑通链路 + CI 冒烟」的用途，不能被当成检索质量证据；② `EMBEDDING_BATCH_SIZE=10` 是硬上限不是建议值；③ 改 `chunk_size` 必须整份重算——D4 说的「参数改了要重灌」在这里兑现成钱和时间。

### W4 已知局限（主动写）

- 每次检索都要**实时** embed 一条 query：`/v1/search` 端到端 190–260ms 里 embedding 占大头，HNSW 检索本身 <10ms。
- 只测了 21 份 / 1587 切片，10 万切片的重灌时间与成本是**线性外推**，没有实测。
- 没做批内并发：92s 是单进程串行；加并发要自己控 RPM/TPM 并重测延迟（本机走代理，已含代理开销）。
- 重灌是「清库重来」（`delete(Document)` 级联删 chunks），生产环境要停机窗口或双写切流量，W4 不实现。
- 计量在脚本里（`subclass DashScopeEmbedder` 抓 `usage.total_tokens`），没进 `usage_events` 表。

---

## W5 · 检索侧（D1–D6 完成 → P1-③ 达成）

> 收口 commit `76ee4dc`（第 53 条）。7 条 commit，`0ca6025` → `76ee4dc`。**实际投入 2 小时 26 分**（`44f689e` 21:32 → `76ee4dc` 23:58），88 个文件操作、+7,061/−98 行。

| 里程碑 | 课程计划 | 实际做了什么 | 偏差原因 | commit |
|---|---|---|---|---|
| **M1** | D2 前半：混合检索的 BM25 那一路 | 中文分词 + BM25 打分 + 词频落库 + 回填脚本 | 先解决「分词」，没有分词就没有 BM25 | `0ca6025`（17 files +1223/−18） |
| **M2** | D1 + D2：Query 理解、三模式可切换 | `hybrid.py`（RRF 融合）+ 三模式路由 + `RerankClient` | D1 的改写被推后到 M5，因为有历史的改写才有意义 | `7ce8410`（18 files +1555/−21） |
| **M3** | D3：Rerank top-20 → top-3~5 + 耗时收益表 | `rerank/pipeline.py` 接进 `/v1/search`、双开关、五路降级、`rerank_eval.py` 出表 | —— | `da13658`（18 files +933/−16） |
| **M4** | D4：生成 + 强制引用 + 低置信拒答 | `rag/answer.py` + `POST /v1/ask` + `ask_smoke.py` 真机冒烟 | —— | `a17de04`（11 files +1201） |
| **M5** | D5：多轮 + 最近 3–5 轮 + 早期摘要 + 指代消解 | `conversations` 加 5 列 + `rewrite.py` + 意图分流 + `multiturn_smoke.py` | D1 的改写在这里补齐 | `8d87edd`（17 files +1730/−34） |
| **M6** | D6：端到端联调 + README + 博客 | 调试页问答卡 + 引用跳转 + README 414→479 行 + `decisions-w5.md` 211 行 + 截图 | —— | `fda8953`（5 files +409/−9）+ `76ee4dc` |

### 一次 `/v1/ask` 的完整链路（八步，面试可背）

```text
POST /v1/ask
  → ① 读历史        只在带 session_id 时才查库；turn_index DESC LIMIT 3 再翻正序
                    + summarize_earlier() 把更早的问句串成一句（不调 LLM）
  → ② 意图分流      寒暄正则命中 → 短回，不检索 / 不调模型 / 不落库
  → ③ 指代改写      无历史 或 问句够长且无指代 → 跳过；失败自动降级成原问题
  → ④ 检索          bm25 → 只走 chunk_terms，不调 embedding（省 ~230ms 网络）
                    vector / hybrid → 两路各召回 max(4*top_k, 20) → RRF(k=60)
  → ⑤ 精排（可选）   候选 20 → qwen3-rerank → top_k；五路失败都降级成融合顺序 + reason
  → ⑥ 拒答（生成前） top-1 余弦距离 > 0.55 → 拒答，不调模型（usage 全 0、provider="none"），仍落库
  → ⑦ 生成          资料块 + 每句要求标 [n] + 无依据就说不知道；温度 0；run_in_threadpool
  → ⑧ 引用与落库    模型只写 [n]，编号→片段映射在后端；越界进 invalid_citations，正文有编号未匹配进 uncited
```

### 六个有名字的决策点

1. **分词口径**：CJK bigram + 拉丁 `[0-9a-z]+`，索引与查询**只有一处**实现（`lexical/tokenizer.py`）。
2. **融合用排名不用分数**：RRF `1/(k+rank)`，k=60——余弦距离与 BM25 分不同量纲，加权和要先归一化，而归一化需要跨请求的分布假设。
3. **两段式精排**：初召回 20 → 重排 → 取 5；精排**不做重试**，失败就降级。
4. **拒答量尺用向量余弦距离**，不用 rerank 的 `relevance_score`（后者是请求内相对分数，换个候选池就变）。
5. **改写条件触发**：只在「问句短」或「含指代词」且有历史时改写，且失败一律退化成原问题。
6. **引用由后端造**：模型只负责句末写 `[n]`，映射、越界检测、未引用检测全在后端。

### W5 关键数字

| 指标 | W4 收口 | W5 收口 |
|---|---|---|
| 测试 | 392 | **564**（unit 429 / api 115 / integration 20） |
| 覆盖率 | 93.26% | **93.98%**（3721 语句 / 224 未覆盖） |
| mypy 覆盖 | 114 文件 | **142 文件** |
| 检索能力 | 仅向量 | `vector` / `bm25` / `hybrid` 三模式 + 精排 |
| 词频表 | 无 | `chunk_terms` **196,427 行 / 20 MB**，回填 8,631 ms |
| 融合 | 无 | RRF k=60，候选池 `max(4*top_k, 20)` |
| 精排 | 无 | `qwen3-rerank`，20 候选，**平均 287 ms/次、约 ¥0.003/次**，五路降级 |
| 问答 | 无 | `POST /v1/ask`，真机 **2 条引用 / 1,736 tokens / 2,215 ms** |
| 多轮 | 无 | `session_id` + 最近 3 轮 + 条件改写（追问 1,302 tokens） |
| 拒答 | 无 | 余弦距离 **0.55**（无关问题实测 0.662 / 0.656），**拒答 0 token** |
| 迁移链 | `w4_0001 → w4_0002` | **`w5_0001 → w5_0002`**（`chunk_terms` + 会话 5 列） |
| 镜像 | 355 MiB | **485.5 MiB**（行数涨了，无新运行时依赖） |

### W5 的三条「不好看但诚实」的话

1. **M3 的收益表当时是「精排零提升」**（vector 5/6 → +rerank 3/6）。这个结论在 W6 被推翻：候选池只有 5 条，精排无事可做。**W5 拿到的「精排无用」是装置缺陷，不是结论。**
2. **6 条 query 的 gold 是循环论证**——gold 来自检索结果本身。真正的评测集要等 W6。
3. **W4 和 W5 都没留下周记**（周记是 W5 收口时才补的），当天的记录全在 commit message 和 `decisions-w5.md` 里。这不是「忘了写」，是「当时没写，一周后凭 commit 反推」——代价是细节缺失。

---

## W6 · 评测周（D1–D6 完成 → P1 v1.0 达成）

> 收口 commit `2d377f1`（第 60 条）。7 条 commit，`8629b07` → `2d377f1`。
> **这一周和前面五周有本质区别：前五周在「造东西」，这一周在「造衡量东西的尺子」，然后发现尺子比东西更容易错。** 七个 commit 里有五个的第一版是错的。

| 天 | 任务 | 状态 | 产出 |
|---|---|---|---|
| D1 | 120 条标注评测集 | 完成 | `8629b07`；`eval/dataset.jsonl` 120 条 / 41.5 KB（factual 40 / multi_hop 30 / table 25 / no_answer 25）；`eval/README.md` 139 行；四道机器校验（schema / counts / gold / 泄漏），一个字节不过就不写盘 |
| D2 | 四模式检索基线 | 完成 | `a03d14d`（11 files +20,819/−1，其中 19,160 行是 `eval/baseline.json`）；新增 `src/lab/eval/{dataset,metrics,runner}.py` + `scripts/eval_retrieval.py` |
| D3 | 生成质量指标 + 双评判官 | 完成 | `9714e9a`（10 files +4,654/−1）；`src/lab/eval/{judge,generation}.py` + `scripts/eval_generation.py` **自写 LLM-judge** |
| D4 | 粒度 × 组合实验矩阵 | 完成 | `6b395bf`（7 files +3,929）；`chunk_size ∈ {300,400,800} × {vector, vector+rerank, hybrid, hybrid+rerank}` = 12 组；另加 `scripts/snapshot_gold.py` + `src/lab/eval/coverage.py` |
| D5 | 两个痛点 + 一件计划外的事 | 完成 | `7a958b9`（28 files +20,947/−121）；① 表格符号私用区码点归一化 ② 双信号拒答 ③ **计划外：DashScope 欠费 → 接本地 LM Studio** |
| 前置 | 修装置 | 完成 | `30786c6`；`fix(w6-pre)` 扩精排候选池 + 暴露检索旋钮 |
| D6 | 总报告 | 完成 | `2d377f1`；`docs/rag-eval-report.md` 303 行 + README 评测章节 |

### 四模式检索基线（真库 1587 切片 / 真 DashScope / 真 qwen3-rerank / 43.98 s / rerank 706,932 tokens）

| 模式 | R@1 | R@5 | R@10 | MRR | nDCG@10 | 平均耗时 | badcase |
|---|---|---|---|---|---|---|---|
| `vector` | 0.4667 | 0.8263 | 0.9105 | 0.6477 | 0.6970 | 5.1 ms | chunk 1 / retrieval 3 |
| `bm25` | 0.2912 | 0.5211 | 0.5895 | 0.4298 | 0.4583 | 8.8 ms | chunk 4 / retrieval 34 |
| `hybrid` | 0.4193 | 0.7895 | 0.9281 | 0.6045 | 0.6762 | 14.0 ms | chunk 1 / retrieval 4 |
| `hybrid_rerank` | **0.7123** | **0.9421** | **0.9632** | **0.8794** | **0.8838** | 296.3 ms | **chunk 1** |

**核心结论**：`hybrid_rerank` 的 Recall@5 比 `hybrid` 高 **15.3pp**（0.7895 → 0.9421），代价是 **21.2 倍延迟**（14.0 → 296.3 ms）。**W5 那次「精排无用」完全是装置缺陷**——候选池只有 5 条，精排无事可做。

**按题型拆开（全文最反直觉的一条）**：

| 模式 | 事实（40） | 多跳（30） | 表格（25） |
|---|---|---|---|
| `vector` | 0.8875 | 0.6333 | **0.9600** |
| `bm25` | 0.6250 | 0.7167 | **0.1200** |
| `hybrid` | 0.8375 | 0.7500 | 0.7600 |
| `hybrid_rerank` | 0.9625 | 0.9000 | 0.9600 |

**BM25 在表格题上塌到 0.12，纯向量是 0.96。** 表格切片多是 `| 指标 | 值 |` 这种短结构，CJK bigram 切出来全是高频噪声词；向量的整体语义反而能对上。这条数字直接解释了「加 BM25 会拉低表格题」。

### 装置 bug 清单：五个 commit 的第一版都是错的

| # | bug | 症状 | 根因 |
|---|---|---|---|
| 1 | **判官把引用编号打乱了** | multi_hop faithfulness **0.2083** | `_format_chunks` 打乱后**按新位置重编号** → 判官看到的 `[2]` 是另一段内容，把正确引用判成「张冠李戴」。修：编号钉在内容上，只打乱展示顺序。修完 **0.2083 → 0.8000**，只改一行 |
| 2 | 拒答口径漏第三种信号 | 有效拒答只有 16/120 | 模型一边说「资料未给出」一边照常引用 → `uncited=False` 被算成作答（116 条作答里 24 条） |
| 3 | 无答案题不该判 relevance | no_answer relevance **0.1905** | 「答案有没有回答问题」对无解的题没意义，正确拒答必然 fail |
| 4 | `unknown` 混淆三种情况 | unknown 恰好 = 25（= 无答案题数） | ① 后端拒答没调判官 ② 无答案题按设计不判 ③ 判官真失败。拆成 `abstain_skipped` / `relevance_skipped` / `unknown` |
| 5 | **`n-017` 是标注错误** | 该拒没拒 | 原题问「Adam β1 β2」，标注假设语料没有，但 chunk 277 明写 `β1 = 0.9, β2 = 0.98`。**系统答对了反而被记成错误** |
| 6 | **精排只取 10 条候选而非 20** | 第一轮跑出「精排只 +7~13pp」 | 内证：精排组合的 Cov@10 与同档不精排**完全相同**（400 档都是 0.9117）——结构上只能说明精排没在更大池子里挑。根因 `run_spec` 里 `hybrid_search(..., top_k=DEPTH)` 无条件取 10。**这正是 W5「精排零提升」的同一种错误，我在自己的新装置上又重演了一次** |
| 7 | 审校脚本迭代四轮 | v1 报 10 条可疑 → v2 涨到 45 → v3 降到 9 → v4 **0 条** | v2 那 45 条里绝大多数是我自己的正则写得比正文还严。**审校工具本身不可靠时，它给的「可疑清单」是负资产** |

### 生成指标（修完重跑 579.7 s / 生成 $0.0136 / 判官 422 次）

| 指标 | 值 | 分母 | 口径 |
|---|---|---|---|
| faithfulness | **0.9890** | 91 = 83 graded + 8 conflict | 90/91，含人工校准修正 |
| answer relevance | **1.0000** | 91 | 95 条可答题里 91 条送判，全 pass |
| citation hit | **0.9787** | 94 | 92/94，引用的切片里有 gold |
| abstain accuracy | **0.9583** | 120 | 115/120 |

**为什么 faithfulness 分母是 91 而不是 83**：干净的 `83/83 = 1.0000` 是「剔掉全部 conflict 后剩下的都是判官认可的」，读起来像橡皮图章。正文口径用 adjusted：把 8 条 conflict 按人工校准结论（7 条实际正确）加回，`(83+7)/(83+8) = 90/91 = 0.9890`。**两个数都摆在报告里，读者自己选。**

**分型表要非常小心地读**：四个题型的 faithfulness / relevance 全是 1.0000，看起来完胜，实际是 `refusal_skipped=24` 把分母削掉了——24 条自陈无依据的答案不送判官（其中 4 条正是真错误），`no_answer` 的 faithfulness 只剩 1 条进分母。所以分型的「100%」不是「没问题」，是「有问题的那部分被规则挡在分母外」。

### 12 组实验矩阵（第二轮 521.2 s）

| chunk_size | 组合 | Cov@1 | Cov@5 | Cov@10 | 耗时 | 5 条上下文 | 精排 tokens |
|---|---|---|---|---|---|---|---|
| 800 | vector | 0.4420 | 0.8389 | 0.9168 | 4 ms | 4557 字 | —— |
| 800 | vector+rerank | 0.7609 | **0.9421** | 0.9538 | 296 ms | 3453 字 | 1,012,766 |
| 800 | hybrid | 0.4383 | 0.7624 | 0.9059 | 13 ms | 4231 字 | —— |
| 800 | hybrid+rerank | 0.7658 | 0.9348 | 0.9516 | 306 ms | 3807 字 | 1,029,180 |
| 400 | vector | 0.4725 | 0.8315 | 0.9117 | 2 ms | 3134 字 | —— |
| 400 | vector+rerank | 0.7003 | 0.9338 | 0.9602 | 282 ms | 2579 字 | 718,663 |
| 400 | hybrid | 0.4287 | 0.7876 | 0.9300 | 14 ms | 2745 字 | —— |
| 400 | hybrid+rerank | 0.7147 | 0.9384 | 0.9601 | 289 ms | 2739 字 | 706,553 |
| 300 | vector | 0.3944 | 0.7415 | 0.8445 | 6 ms | 2630 字 | —— |
| 300 | vector+rerank | 0.6381 | 0.8524 | 0.8833 | 277 ms | 2341 字 | 612,801 |
| 300 | hybrid | 0.3654 | 0.7191 | 0.8317 | 16 ms | 2353 字 | —— |
| 300 | hybrid+rerank | 0.6462 | 0.8620 | 0.8882 | 284 ms | 2389 字 | 596,474 |

重灌数据：300 → 1872 切片 / 800 → 1187 / 400 → 1587；`index_seconds = {400: 0.0, 300: 111.1, 800: 81.2}`；embedding 调用 195/125/166 次，**缓存命中率仅 1.8–2.5%**（换粒度后 `content_hash` 全变，两层缓存都没用）。

**换 chunk_size 的技术障碍（不解决则全部数字都是垃圾）**：重灌后 `chunk_id` 全部重排，`dataset.jsonl` 的 `gold_chunk_ids` 指向完全不相关的内容——此时按 id 算 Recall，得到的数字**既不是 0 也不对**，是最难查的那类错。两步解法：① `scripts/snapshot_gold.py` 在 400 切片还在时把 72 个 gold 切片存进 `eval/gold_snapshot.json`（112,608 B）② `src/lab/eval/coverage.py` 按**内容覆盖率**跨粒度计量，单位是句子/表格行而非字符（`MIN_UNIT_CHARS = 12`、`hit_floor = 0.5`）。**已知软肋**：多片首尾相接可能拼出原文不相邻的句子，靠 12 字门槛压制但无法根除。

**六条结论**：
1. **400 vs 800 打平**（0.9384 vs 0.9421，差 0.4pp = 噪声级），但 800 每问多塞 **1068 字（+39%）**。→ 默认 400 站得住。**不是「没测过」，是「测过之后发现不值」**。
2. 同一组合横比：`vector+rerank` 上 800 比 400 **+0.8pp 但 +34% 上下文**；`hybrid+rerank` 上 800 反而 **−0.4pp 但 +39% 上下文**。两个方向相反 → 差距在噪声里。
3. **精排三档都稳**：800 **+17.2pp / 24 倍延迟**、400 **+15.1pp / 20 倍**、300 **+14.3pp / 18 倍**。粒度和精排收益正相关——候选文本越长、RRF 排名越粗，cross-encoder 越能捞回来。
4. **300 掉 7.6pp**：语料里答案跨度普遍 >300 token，切太碎会把一句话切成两半。
5. **hybrid 仍输纯 vector 4.4pp**（与 D2 的 id 口径 0.7895 vs 0.8263 方向一致）→ **不是口径问题**，是 BM25 的强项（精确术语）被这批语料的同义表述稀释了。
6. **Cov@1 远低于 Cov@5**（0.47 vs 0.93）：一条答案常跨两片，第一名很难单独覆盖完整答案。对外讲结论用 Cov@5。

### D5 两个痛点

**痛点 1：表格符号——诊断推翻了自己的假设**

原假设（写在 D2 报告里）：「表格勾选符号在 TSV→Markdown 时丢失」。三路取证推翻它：① `cell.text` / `run.text` / XML `<a:t>` 三路取值**完全一致**（python-pptx 没丢字符）② XML 原文是 `<a:sym typeface="Wingdings 2" .../>`，符号字体记在 `a:sym` 里，所以 `run.font.name` 返回 `None`（它只读 `a:latin`）③ 落库后仍是 `U+F050` / `U+F04F`（私用区码点），`strip_control_chars` 的 `[\x00-\x08\x0b-\x1f\x7f]` 不含私用区。

**→ 真正的问题不是「丢了」，是「存成了无法解释的码点」**。embedding 与 LLM 看到 `\uf050` 等于什么都没看到。

**这个误判的代价值得记下来**：在 psql 里看到「全空单元格」，实际是**终端渲染不了私用区字符**的显示假象。**教训：下结论必须看码点，不能看终端回显。**

全库扫描：**23 个私用区字符，2 个切片，1 个文件**（`Boukhers_aFDO_ISWC2026_Bari.pptx`）；docx 的 `<w:sym>` **0 处**、pdf 的 PUA span **0 处**。修法：新模块 `src/lab/rag/cleaning/symbols.py`，`_SYMBOL_MAP = {"\uf050": "✓", "\uf04f": "✗"}`。映射依据**不是查 Wingdings 字体表，而是表格语义**：这张表后三行只有 aFDO 一列打勾，正是 t-001 问的——`U+F050` 必须是 ✓、`U+F04F` 必须是 ✗，自洽。其余私用区字符（p14 的 `F08C`/`F08D`）无证据支持任何语义 → 保守删掉。

落点：`cleaning/pipeline.py` 里 `text = strip_control_chars(block.text)` **之后、分支之前**——表格块和正文块都生效。为什么不放 `tsv_to_markdown`？因为 p14 那两个符号在**正文块**里，放表格转换函数只修一半。

**单变量增益（最有说服力的一个数字）**：同一张表、同一个 embedder、同一个问题，cosine **0.3292（PUA）→ 0.3684（✓/✗），+0.0393**；同页干扰段落是 0.3497。**修复前：表格比同页的无关段落还低 → 结构上不可能被召回。**

**痛点 2：拒答——加信号，不是调阈值**

为什么不能靠调阈值：实测可答题最高距离 **0.4345** vs 无关题最低 **0.3882**——**两个分布重叠，单轴在数学上不可分**。任何阈值都是在漏拒和误拒之间做交换。

离线重放（用已有的 120 条 `generation.json`，零成本）：

| 口径 | 判对 | 准确率 | 漏拒 | 误拒 |
|---|---|---|---|---|
| A. distance 阈值（现状） | 99 | **0.8250** | **21** | 0 |
| B. + 零引用 | 111 | **0.9250** | 8 | 1 |
| C. + 正文自陈无依据 | 115 | **0.9583** | 1 | 4 |

关键发现：**`uncited ⊂ says_no_evidence`（14/14 全重叠）**，另有 **10 条带引用但正文自陈无依据** → 只做 `uncited` 会漏 10 条。所以实现 `says_no_evidence` 一个信号覆盖两个。落地：`rag/answer.py` 加 `ABSTAIN_MARKER = "没有找到足够依据"` + `looks_abstained()`，**只认固定话术，不做「未提及/无法」这类宽松匹配**——宁可漏判不可误判，测试里专门有一条断言它不认正常答案。`AskResponse` 加 `no_evidence: bool`，**不并进 `abstained`**（后者的契约是「没调模型」）。

`looks_abstained` **从 `lab.eval` 搬进了 `lab.rag`**，`eval/generation.py` 改成 re-export。理由：它现在是生产逻辑，留在 eval 里会让 `lab.api` 反向依赖 `lab.eval`。**评估脚本与线上必须跑同一份实现，否则迟早漂移。**

**计划外：DashScope 欠费 → 接本地 LM Studio**。D5 中途 DashScope 报 `Arrearage`（embedding 完全调不动），用户说「用本地向量模型吧」。本地 `hybrid_rerank` Cov@1/5/10 = 0.6228 / 0.8947 / 0.9211（1052ms），云端是 0.7123 / 0.9421 / 0.9632，**差 4.74pp**——本地 embedding 弱，两套语义空间不可横比。

### W6 关键数字

| 指标 | W5 收口 | W6 收口（P1 v1.0） |
|---|---|---|
| 测试 | 564 | **735** |
| 覆盖率 | 93.98% | **94.10%** |
| 源码规模 | 10,694 行 / 80 文件 | **12,524 行 / 90 文件** |
| 测试规模 | 9,003 行 / 62 文件 | **10,957 行 / 72 文件** |
| commit | 52 | **59** |
| 检索 Recall@5 | 无可信数字 | **0.9421**（hybrid_rerank / 95 条可答题） |
| 检索 MRR | 无 | **0.8794** |
| 精排增益 | 「零提升」（假） | **+15.3pp / 21 倍延迟** |
| faithfulness | 无 | **0.9890** |
| citation hit | 无 | **0.9787** |
| 拒答准确率 | 无（单阈值漏拒 21/120） | **0.9583** |
| 评测集 | 无 | **120 条 / 4 类型 / 72 gold** |
| 实验组数 | 6 条 query（gold 循环论证） | **12 组矩阵**（gold 人工标注） |
| 判官成本 | —— | **¥0.014 / 120 条** |
| 单次评测耗时 | —— | 检索 44 s / 生成 580 s / 矩阵 521 s |
| 评测产物 | 无 | **`eval/` 45,264 行 / 19 个文件**（占 W6 全部改动行的 88%） |

### W6 已知局限（十条，主动说，不等被问）

1. **判官过严只会低估**——所以 0.9890 是下界，不是精确值。
2. **判官抓不准多引用编号归属**——conflict 集中 6 条全在 multi_hop，是模型能力边界不是 prompt 问题。
3. **faithfulness 测不出「答非所问」**——`m-007` 跨年串档是结构性盲区，只能靠 badcase 人工核查。
4. **`looks_abstained` 藏了「该答却拒」**——4 条真错误（`f-034`/`f-039`/`m-016`/`t-001`）在 faithfulness 表里看不见。
5. **`n-022` 真漏拒**——唯一一条既没被距离阈值拒、也没自陈无依据、但该拒的题。
6. **覆盖率口径有软肋**——多片首尾相接可能拼出原文不相邻的句子，只能读相对趋势。
7. **评测集可能仍有错标**——`n-017` 和 `f-040` 都是 D3/D2 才发现的。
8. **本地后端 4.74pp 差距**——本地 embedding 弱，且两套语义空间不可横比。
9. **`t-001` 的双重失败**——符号修好了（文本里有答案了），但本地 0.6b embedding 召不回。
10. **`docs/progress.md` 没更新**——停在 W3（**本条已在 W6.5 之后补上**）。

---

## W6.5 · Web 控制台（M0–M6 完成；M6 的 README 部分由下一节补齐）

> 5 条 commit：`5176ae9`（鉴权 + `/app` 挂载 + 流式记账）、`e3f7a45`（鉴权与挂载的 HTTP 契约）、`4da25d9`（React 控制台）、`f96dac4`（Dockerfile web stage）、`9a64d0a`（README）。第 59 → 64 条。
> 上一棒 `WebUI-交接文档-v2.md`（1628 行）规划了 6 个模块，并明确要求「**每做完一个模块停下简报，等『继续』再动手**」。实际执行严格按这个节奏走，中途用户改了四次需求。

| 模块 | 计划 | 实际 | 偏差 |
|---|---|---|---|
| M0 修 build | 15 min | ✅ 删 `assets/`、重写 `App.tsx`、改 `index.html`，`VITE_BASE=/app/ pnpm build` 通 | —— |
| M1 lib 层 | 2 h | ✅ `lib/api.ts` 843 行 + `lib/format.ts` 153 行；用 16 条断言的探针验 SSE 解析（跑完即删） | **比估计重：SSE 手写解析比想的细** |
| M2 外壳 | 1.5 h | ✅ 侧栏/顶栏/令牌面板/三态组件/5 个空壳页 | 改了 3 处交接文档的写法 |
| M3 运行状态页 | 1.5 h | ✅ KPI + 模型表 + 两图 + 明细表 + Prometheus 原文 + 熔断/并发/超时 + 追踪 | 比估计重：图表 Y 轴踩坑 |
| M4 检索问答页 | 3 h | ✅ 上传 / 检索 / 问答三区块，三种拒答视觉、精排元信息、引用卡片 | 最重的一页，改动 8 个文件 |
| M5 对话+抽取+M1 | 2.5 h | ✅ SSE 逐字 + 非流式对照 / 等宽 schema + 本地校验 / M1 对照表 | **「坏 schema」按钮在旧页面上根本没实现过** |
| M6 收尾 | 1 h | ⚠️ **当时只完成一半**：e2e 五条跑通、深色模式补齐；`web/README.md` 与根 README 章节没写 | 被新需求打断两次；**README 部分在本次 provider 功能里补齐** |

**用户中途改了四次需求**（都已完成）：① 「只留对话和检索问答」→ 删了抽取 + M1 两页 ② 「统计运行状态的这一 tab 别删」→ 恢复运行状态页（最终 4 页）③ 「别把 ui 里面塞那么多文字说明，ui 是给用户看的，不是给程序员看的」→ 全站文案重写 ④ 「把问答和检索这两个分开成 2 个 tab」/ 方舟截图 / 「把那个流式对话不计费的功能去掉，我允许你动后端」→ 拆页 + 对话页重做 + 流式记账。

### 前端规模（实测，W6.5 收口）

```
web/src          73 文件 / 9,560 行   ← ts + tsx 全部
  ├ 自写         38 文件 / 5,778 行   ← 61%
  └ 第三方       35 文件 / 3,782 行   ← 39%（ui 32 个 + reui 1 个 + hooks + utils）
     ├ components/ui    32 文件 / 3,582 行   shadcn 生成，只装不改
     ├ components/reui   1 文件 /   180 行   Frame 容器，只装不改
     └ hooks/use-mobile  1 文件 /    19 行
```

| 层 | 文件 | 行数 | 内容 |
|---|---|---|---|
| `lib/` | 6 | 1,236 | `api.ts` 843（全部端点 + 手写 SSE + 错误归一）、`format.ts` 153、`tabs.ts` 82、`theme.ts` 79、`app-state.ts` 78 |
| `components/` | 12 | 1,240 | `state.tsx` 248（空/载/错三态）、`token-sheet.tsx` 151、`panel.tsx` 128、`app-state-provider.tsx` 125、`nav-user.tsx` 120、`app-sidebar.tsx` 106、`top-bar.tsx` 102、`theme-provider.tsx` 84 … |
| `features/` | 19 | 3,150 | rag 13 文件 1,720 / ops 4 文件 814 / chat 2 文件 616 |
| 根 | 2 | 153 | `App.tsx` 131、`main.tsx` 22 |

构建产物（`VITE_BASE=/app/ pnpm build`）：`index-*.js` 892,897 B（gzip 265,854）/ `index-*.css` 124,133 B（gzip 19,041）/ `index.html` 1,853 B。依赖 13 个运行时（react 19.3 / recharts 3.8 / lucide-react 1.70 / radix-ui 1.8 / sonner 2.0 / cn 0.5 / next-themes 0.4 / shadcn 4.23 / tw-animate-css）+ 9 个开发（vite 8.3 / typescript 7.0 / oxlint 1.90 / tailwind 4.3）。

### M1：手写 SSE 解析器要处理的四种边界

`web/src/lib/api.ts` 的 `streamChat` 不用 `EventSource`（它只支持 GET），手写 `TextDecoder` + buffer：

1. **心跳注释行**：`:` 开头直接跳过（后端用 `: ping` 防网关超时）
2. **跨 TCP 分块帧**：一个 `data:` 行可能被切成两个 chunk 到达，buffer 未遇到 `\n\n` 不解析
3. **流内错误事件**：`data: {"error": {...}}` 要在流里抛 `ApiError`，而不是当成正常块
4. **`[DONE]` 缺失**：上游异常断开时可能收不到 `[DONE]`，靠 `onUsage` 是否触发 + 流结束判断，不能死等

原为一次性探针压了 16 条断言，**没落成正式用例**（前端零自动化测试是 W6.5 最大缺口，见 §16 遗留 ②）。

### M4/M5：前端把后端契约的错全翻出来了

| 问题 | 现象 | 修法 |
|---|---|---|
| `chunk_id` 类型错 | 前端 TS 定义与后端返回不一致 | 后端 schema 对齐 |
| `rerank` 响应形态错 | `AskRequest.rerank` 是**开关**，`AskResponse.rerank` 是**元信息**，同名不同义 | 前端只能靠类型区分；这是后端既有设计，不改契约只加注释 |
| **账本漏洞：流式调用从来没记过账** | `/admin/usage` 的 `requests` 不增长 | 改造 `provider → router → client → api` **四层透传 `on_usage` 回调**；策略是「拿不到就不估算」，保证账本不掺假数据 |

### W6.5 关键数字

| 指标 | W6 收口 | W6.5 收口 |
|---|---|---|
| 后端测试 | 735 | **754** |
| 后端覆盖率 | 94.10% | **94.04%**（−0.06pp：新增分支比新增测试多） |
| 后端源码 | 12,524 行 / 90 文件 | **12,831 行 / 91 文件** |
| 前端代码 | —— | **5,778 行 / 38 文件** |
| 前端第三方 | —— | 3,782 行 / 35 文件 |
| 前端打包 | —— | **JS 892,897 B / CSS 124,133 B** |
| 页面数 | 旧单页 5 tab | **新 SPA 4 页 + 旧单页 5 tab 并存** |
| 鉴权 | 无 | **可选（留空不校验）**，只保护 `/v1/*` 与 `/admin/*` |
| 流式对话记账 | ❌ 不记 | **✅ 记** |
| 深色模式 | ❌ token 在但没人激活 | **✅ 可用 + 首屏无闪**（HTML 内联守卫脚本） |
| 前端自动化测试 | —— | **0**（最大缺口） |

### 为什么鉴权用 `Depends` 而不是 ASGI middleware

middleware 在路由匹配前执行，没法按路径区分，只能维护白名单——漏了 `/healthz` 容器会反复重启，漏了 `/metrics` 监控全瞎，漏了 `/` 打开页面先弹 401。「忘记给某个路由加保护」的爆炸半径远小于「白名单写错」。

---

## W6.5 补：自定义模型提供商（本次）

> 用户起点：一张模型设置页截图 + 三条决策（「1、只写不读。2、不用加第五个 tab，就放到原本 web ui 的填写令牌的那个里面，就是把原本填写令牌的 ui 拓展下。3、只做 OpenAI Chat Completions。DeepSeek 账号 ● 已登录，这个东西砍掉，你是对的，我不打算搞账号体系。」）。

### 做了什么

在原有 4 页控制台上加**每请求模型路由**：可以在 UI 里登记第三方 OpenAI 兼容网关（地址 + 密钥 + 模型目录），对话页选中的模型会成为该请求的实际目标，provider id 直接当模型前缀（`acme-gateway/gpt-4o-mini`）。

**七步**（约 2 天）：① 基线复验 ② `store.py` + `CustomProvider` + 动态解析 ③ 每请求 model 路由 + 宽松计价 + `/v1/models` + 透传 `payload.model` ④ `/admin/providers` CRUD + `models:discover` 代理 + 缓存失效 ⑤ 设置抽屉加 tabs + 令牌页迁入 ⑥ 新建/编辑/删除表单 + 获取可用模型 ⑦ 对话页模型选择器 + 持久化 + 端到端验收。

### 核心设计：**只写不读**

访问令牌仍存浏览器 `localStorage`（不变）；**提供商 API 密钥存服务端 `data/providers.json`（0600）**，GET 只返回 `has_key` + `key_hint`（末 4 位，形如 `sk-…a1b2`），**永不回传明文**。密钥只在两个时刻离开文件：发给上游、以及用户自己填的那一次。

理由：浏览器里存第三方密钥，等于任何一个 XSS 都能拿；而这个功能的使用者是「自己在本机跑」的单人场景，服务端文件 + 0600 是够用且最少动件的方案。代价是没有加密（明文落盘）——所以 `.gitignore` 的 `data/` 必须继续挡住它（`data/providers.json` 不进 git）。

### 数据落 `data/providers.json`，不入 DB

```json
{"version": 1, "providers": [{"id","label","base_url","protocol","api_key","models":[],"created_at"}]}
```

不做 Alembic 迁移的理由：这是**配置**不是**业务数据**，没有关联查询需求，也没有多写者。JSON 文件 + tmp/`os.replace` 原子写 + 0600 就够；换成表要多一条迁移、多一个 session 依赖，收益是负的。**并且故意不缓存 `data/providers.json`**——KB 级文件的读取代价远小于一整类缓存失效竞态（`get_client.cache_clear()` 只在写操作后调）。

### 校验规则（`store.py`）

| 规则 | 值 | 理由 |
|---|---|---|
| provider id | `^[a-z][a-z0-9-]{0,31}$` | 它是**模型前缀**，必须能出现在 `acme/model` 里 |
| 保留 id | `{deepseek, openai, mock}` | 与内置 `_REGISTRY` 冲突 |
| 协议 | 只 `openai-chat` | 用户决策 3 |
| `base_url` | 必须带 scheme，尾斜杠 strip | 拼 `/chat/completions` 时不能双斜杠 |
| 模型数 | ≤200 | 防止把上游 2000 个模型全灌进来 |
| `api_key` | ≤4096 字符 | 边界测试覆盖 |
| label | 空白回落成 id | 空 label 在 UI 里不可见 |

### 改动的文件

**后端**：`core/cost.py`（+`is_priced` / `try_estimate_cost`）、`providers/base.py`（两处改用宽松计价）、`providers/registry.py`（95 行重写，动态解析）、`core/client.py`（`model=` 形参 + 自定义 provider 进 fallback 链）、`core/router.py`（`_ordered()`）、`api/errors.py`（3 个新错误码 + `unknown_model`）、`api/main.py`（`register_provider_routes` + 透传 `payload.model`）、新 `providers/store.py`（277）/ `providers/custom.py`（49）/ `api/provider_routes.py`（303）。

**前端**：删 `components/token-sheet.tsx`（151）→ 新 `features/settings/settings-sheet.tsx`（179）、`features/settings/providers-section.tsx`（577）、`features/settings/use-providers.ts`（65）、`features/chat/use-model-catalog.ts`（101）；`lib/api.ts` 843 → 993；9 个文件的状态名从 `tokenSheetOpen` 改为 `settingsOpen`；`features/chat/use-chat.ts` 282、`chat-page.tsx` 410。

**测试**：新 `tests/unit/test_provider_store.py`（381）、`tests/api/test_api_providers.py`（387）、`tests/unit/test_provider_registry.py`（357）。

### 两个真 bug（只有真跑起来才暴露）

**bug 1：点名 provider 被静默换掉（安全缺陷）**

现象：选中 `acme/model` → 删掉该 provider → 发消息，请求**静默发给 `.env` 的默认 DeepSeek 并返回 200**。用户以为在跟自己的网关对话，实际拿到默认厂商的回复，账单记在默认 key 上，**无任何报错或日志**。

根因链：`client.py` 把 `model` 放进 `LLMRequest.model` → `router.py` 的 `FallbackChain._ordered()` 找不到匹配就 `return self.deployments`（原 docstring 自称「偏好不是硬约束」，是**为兼容 OpenAI 裸模型名**写的）→ `_complete()` 用 `deployments[0]` 开火。

修法（分三层）：`core/errors.py` 新增 `UnknownModelError`（`code = "unknown_model"`）+ `api/errors.py` 加 422 + `client.py` 新增 `_resolve_requested(model)`：**带 `/` 且不匹配就抛 422，裸名仍退默认**（保住 OpenAI 兼容）。前端配套自愈：`use-model-catalog.ts` 发现存着的模型从清单里消失就 `setStoredModel("")` 清空，**不替用户挑替代品**（替用户挑又是一次静默替换）；`state.tsx` 新增 `case "unknown_model"` → 「所选模型不可用」+ `canRetry: false`（原先落 default 分支说「稍后重试」，而这个问题重试一百次也不会好）。

**为什么这条值得写进周记**：它不是一个崩溃，是一个**沉默的账单错误**。没有任何测试会失败、没有任何日志会报警，只有人工核对「我发的请求到底去哪了」才会发现。

**bug 2：390px 下抽屉只有 3/4 宽**

现象：390px 视口下 `[role="dialog"]` 的 `getBoundingClientRect().width = 292.7`（= 390×0.75），右侧露出背景。桌面端因 `sm:max-w-lg` 压到 512px 所以看不出。

根因：`ui/sheet.tsx` 内建 `data-[side=right]:w-3/4`，**属性选择器优先级高于普通类**，`className` 里的 `w-full` 被压掉（class 顺序不决定胜负）。修法：`settings-sheet.tsx` 改 `data-[side=right]:w-full! sm:max-w-lg`（尾置 `!` 提权）。**不改 `ui/sheet.tsx`**——交接文档 §15 规定勿改，且别的 Sheet 可能依赖 3/4 宽。

### 端到端验收（真实 HTTP，29/29 PASS）

假上游 `127.0.0.1:18080` + 后端 8000 + vite 5173。关键证据：假上游日志 `{"auth": "Bearer sk-e2e-test-key-9999", "model": "fake-alpha", "stream": false}` ——**密钥是用户填的（不是 .env 的 DeepSeek key），模型名是剥了前缀的裸名**。

浏览器侧 11 步全走过：输入框下方出现模型选择器 → 顶栏打开「设置」抽屉 → 两个 tab → 新建提供商（含「获取可用模型」在未保存时报错）→ 创建后列表显示 `sk-…7788` → 编辑时 provider id 禁用 → 获取模型自动填入 `fake-alpha\nfake-beta` → 关闭抽屉后选择器出现 4 项 → 选中发消息得到假上游回复且成本 `$0.00`（证明宽松计价生效、未 502）→ 删除时有行内二次确认 → **删除后选择器自动回落到「默认模型」**（自愈生效）。浅色/深色/390px 全无横向溢出。

### 最终验证

| 项 | 结果 |
|---|---|
| `uv run pytest` | **860 passed, 1 warning**（unit 669 / api 171 / integration 20） |
| `--cov=lab` | **4865 语句 / 270 未覆盖 = 94%**（与基线持平）；`provider_routes.py` / `custom.py` / `registry.py` / `client.py` **100%**，`store.py` 99% |
| `ruff check src tests` | All checks passed |
| `mypy src/lab` | Success: no issues found in 94 source files |
| `pnpm exec tsc -b` | PASS |
| `pnpm exec oxlint` | **6 warnings 0 errors**（基线未变，77 files / 116 rules） |
| `pnpm build` | `index-Trex7gI0.js` **910.82 kB**（gzip 273.58）+ `index-DyweeNGW.css` 124.40 kB |
| `page.py` sha256 | `852c2c4a…851f192` **未变**（红线） |

改动面：25 文件 +621/−197，8 个新文件/目录（2,676 行）。

### 文档欠账的收口（本次一并处理）

§16 遗留事项里第 ⑬ 条是「`docs/progress.md` 停在 W3、`blog/06` 之后没写」。这次一起补完：

- `docs/progress.md` 从 256 行扩到近 750 行：W4 / W5 / W6 / W6.5 四章 + 本次「W6.5 补」一节 + W4/W5/W6/W6.5 四条周复盘。数字全部回源到 `W5-周记-2026-11-04.md`、`W6-周记-2026-11-08.md`、`W6.5-周记-2026-11-09.md`、`docs/decisions-w4.md`、`docs/decisions-w5.md`、`docs/rag-eval-report.md`。
- 博客补了三篇：`05-rag-data-pipeline.md`（W4，199 行）、`07-how-i-measured-a-rag-system.md`（W6，260 行）、`08-web-ui-from-scratch.md`（W6.5，277 行）。
- **仍然缺 01（W0）**：W0 已有独立的 `E:\learn\W0-环境与起步记录.md`（184 行），再写一篇博客是重复劳动，如实留空。
- 编号是「周数 + 1」且当初 06 是跳号发布的（`W5-周记-2026-11-04.md` 收尾记录了原委），05 后补之后**没有回头改 06 的编号**——文件名与发布顺序不一致这件事如实留着，不粉饰。

### 本次的三个取舍

1. **只写不读，不做加密回读**：换来「浏览器永远拿不到第三方密钥」；代价是服务端明文落盘 + 依赖 `.gitignore` 挡住 `data/`。
2. **JSON 文件而不是数据库表**：配置类数据不值得一条 Alembic 迁移；代价是失去事务与并发写的保证（单人本机场景接受）。
3. **砍掉账号体系 / Anthropic 协议 / 拖拽排序 / 启用停用开关 / 图标上传 / 分组折叠 / 第五个 tab**：每一项都能做，但没有一项能回答「不做会怎样」。用户自己砍了「DeepSeek 账号 ● 已登录」这个最贵的——**那是要建一整套身份系统的入口**。

### W6.5 补 2：去掉 recharts，把两张图换成自绘 SVG（2026-11-11）

运行状态页有两张图（累积成本曲线、单次延迟曲线），原来用 recharts。收口时
记过一笔「打包未拆包、893 kB 单 chunk」，但没量过里面谁占大头。这次量出来了：
**recharts 一个人占主 chunk 约 370 kB，是整个 bundle 的 40%**。两张图加起来
不到 200 行配置，为它们背 370 kB 不划算。

| | 改前 | 改后 | 差 |
|---|---|---|---|
| JS 主 chunk | 911.33 kB（gzip 273.75） | **547.13 kB（gzip 166.97）** | −364.20 kB / −40.0% |
| CSS | 145.26 kB（gzip 22.35） | **121.12 kB（gzip 18.57）** | −24.13 kB |
| 运行时依赖 | 13 个（含 recharts 3.8.0） | **12 个** | −1 |

做法：从 cult-ui 拷 `analytics-chart`（MIT，单文件 469 行，零运行时依赖）进来，
删掉 `ui/chart.tsx` 与 `pnpm remove recharts`。两个组件签名不变，调用方
（`features/ops/ops-sections.tsx`）一行没改。

**换了之后丢了什么，怎么补的。** 新图没有坐标轴刻度，而原来的两条轴
（`axisUsd` / `axisMs`）是刻意写的 —— 那段注释记着「九个字符塞不进轴宽，
recharts 会把首字符裁掉，刻度看起来像 `i0.000105`」。补偿两处：① 图上方一行
固定文字给绝对值（成本图给累计总额，延迟图给「平均 X · 峰值 Y」），趋势看曲线、
「现在是多少」看这行；② 悬停 tooltip 用 `formatUsd` / `formatMs` 的完整精度，
比轴刻度更准，因为刻度为了塞进轴宽做过位数截断。

**改了三处不符合项目约束的地方**（评估时就记过 cult-ui 的三个硬冲突）：

1. **9 个硬编码 HEX → 语义 token。** 上游是橙→绿装饰色带，本项目主题是纯
   neutral 灰阶，直接用会破坏「只用语义 token」这条线。改成
   `var(--chart-2)` → `var(--chart-4)` 渐变。
2. **删掉入场动画。** 上游有 `requestAnimationFrame` + `strokeDashoffset` 描边
   绘制 + `700 + i * 80ms` 错峰淡入，撞「operational 页无入场动画」这条规则。
3. **把 7 个非组件导出收回模块内部**（`DEFAULT_DATA` / `DEFAULT_GRADIENT` /
   `PALETTE` / `dotColor` / `fmtDate` / `fmtNum` / `EASE_OUT` /
   `AnalyticsTooltip`）。不收回的话 oxlint 的 `react(only-export-components)`
   会一个算一条 warning，把项目基线从 6 条打到 12 条。

**顺带修了一个原来没发现的可读性问题。** 量化对比度时发现
`ui/index.css` 里 `:root` 与 `.dark` 两段给了 `--chart-1..5` **完全相同的五个
值**（0.87 / 0.556 / 0.439 / 0.371 / 0.269），也就是一套「浅底向深」的阶梯。
浅底上正确（1.48 → 15.13），深底上正好反过来 —— 深色卡片是 `oklch(0.205)`，
于是 chart-4 只有 **1.73:1**、chart-5 只有 **1.18:1**，都低于 WCAG 对图形元素
要求的 3:1，曲线右端（最新数据）会融进背景。

**原来的 recharts 版其实更糟**：成本线用的是 `--chart-1`，在浅色下只有
**1.48:1** —— 那条线当时基本看不见，只是没人量过。

修法只动 `.dark` 段，把阶梯镜像成「深底向浅」：0.985 / 0.87 / 0.78 / 0.68 / 0.60。
实测深色卡片（rgb 23,23,23）上对比度 **17.18 / 12.09 / 8.94 / 6.21 / 4.54**，
五档全部 ≥ 4.5（连 AA 正文标准都过了）。浅色段一行未动。`--chart-*` 全项目
只有 `analytics-chart.tsx` 一处引用，改动没有外溢。

**验证**：`tsc -b --force` rc=0；oxlint **6 warnings 0 errors**（基线未变，77 文件
/ 116 规则）；后端 860 passed / 覆盖率 94% / ruff / mypy 全绿；`page.py` sha256
未变。浏览器实测浅色、深色、390px 三档：两张图渲染正确（成本单调上升、
延迟 1.05s → 769ms → 1.81s，平均值与峰值与表格一致），tooltip 悬停到哪个点
显示哪个点、移出全部隐藏，390px 下标题行与数值同行、无裁切、页面不横向滚动。

**没解决的**：主 chunk 547 kB 仍超 Vite 的 500 kB 警告阈值。真要消除得按页
`lazy()` 拆包（对话/检索/问答/运行状态四个页面），那是另一件事。


## W6.5 补 3：对话落库 + 界面收口（2026-11-11）

> 5 条 commit：`1c294b4`（检索/问答显示错的模型名）、`a0e07e9`（对话落库：两张表 + 五个接口）、`71440ad`（会话列表 + 模型可选项）、`0ea97b0`（界面收口第一轮）、`65391a3`（多对话管理搬进侧栏）。第 64 → 69 条。改动面 63 文件 +4,562 −387。

用户这一轮提的是三件事，但真正花时间的是第三件被拆出来的那个前提：**界面上显示的模型名是假的**。

### 一、对话为什么要落库

W6.5 收口时对话页是纯前端的：消息只活在一个 `useState` 里，刷新即全丢。当时的理由是「对话是一次性的，不需要历史」，但这在最基本的用法上就站不住——**用户看不到自己刚才问过什么**。

落库方案评估过两种：`localStorage` 与 Postgres。选 Postgres 的理由不是「更正规」，是「换机器还能看到自己问过什么」和「以后要搜历史」这两件事都做不了在浏览器里；代价是对话功能从此依赖数据库，所以**加了一条硬约束**：

> **保存失败不能挡住对话。** `/v1/chat/completions` 本身完全不碰数据库（这是它能「Postgres 没起也能跑」的唯一原因），这一轮没有改那个性质。保存是**独立的第二次请求**，失败只 toast 一次，用户照常继续聊。

### 二、两张表

```
chat_conversations(id uuid pk, title text, model varchar(128), created_at, updated_at)
chat_messages(id bigserial pk, conversation_id uuid fk on delete cascade,
              role varchar(16), content text, meta jsonb, created_at)
```

迁移 `alembic/versions/w5_0003_chat_conversations.py`（`down_revision = "w5_0002"`）。两个索引各自服务一个查询：`ix_chat_conversations_updated_at`（侧栏按最近更新倒序取前 N 条）、`ix_chat_messages_conversation_id_id`（读一通对话永远是 `where conversation_id = ? order by id`，复合索引让「定位 + 排序」一次走完）。

**为什么不复用 `conversations` 表**（W5 给 `/v1/ask` 建的那张）：它的字段是 `question / answer / citations / session_id / turn_index / rewritten_question / intent / abstained`，`intent` 上的 CHECK 里 `chat` 表示的是「这轮是寒暄」，不是「这是自由对话」；而自由对话没有 question/answer 这样的成对结构——它有 system、有 tool 消息、有中止产生的半句话。硬塞进去会让两边的语义都变形。

三个字段级决定：

1. **`content` 允许空串。** 流式首字未到就被中止时会留下一条空助手消息，前端用 `meta.incomplete=true` 标出来。「这条消息存在但没有正文」和「这条消息不存在」是两件事，后者会让前端把中断位置记错。
2. **`meta` 是 jsonb，后端不解释。** 它装的是前端 `TurnMeta` 的原样快照（模式、耗时、token、模型名、`incomplete`）。后端不摊平成列的理由：这个功能的目标是「刷新后还能看到那次对话当时的样子」，而「当时的样子」包含「这条是中断的半句话」这种纯展示细节；摊平会逼后端跟着前端字段一起变，而它没有立场关心这些。
3. **`updated_at` 不用 `onupdate=func.now()`。** 保存是「删光重写」的一次显式事务，由那一步自己 set。ORM 的隐式钩子在 `session.execute(update(...))` 这条路上一律不生效，那种 bug 很难发现。

### 三、五个接口

| 方法 | 路径 | 做什么 |
|---|---|---|
| `GET` | `/v1/chat/conversations` | 列表：标题 / 时间 / 条数 / 最后一条预览前 80 字 |
| `GET` | `/v1/chat/conversations/{id}` | 读全文（元信息 + 全部消息） |
| `PUT` | `/v1/chat/conversations/{id}` | **全量覆盖**保存 |
| `PATCH` | `/v1/chat/conversations/{id}` | 只改标题 |
| `DELETE` | `/v1/chat/conversations/{id}` | 删会话（消息 CASCADE） |

两条与「MVP 直觉」不同的设计：

**`PUT` 的 id 由客户端给，不是服务端生成。** 对话页的真实顺序是「我先在本地开口说话，说完才想起来该存下来」。如果 id 必须服务端分配，前端就得先 POST 拿 id 再 PUT，多一次往返，而且「拿到 id 之前那几秒发生的事」要另想办法。uuid 由客户端生成则一步到位，服务端只是把它当主键；重复 PUT 同一个 id 就是覆盖，天然幂等。

**保存是全量覆盖，不是增量 append。** 一次对话几十条消息，重写代价远小于维护「客户端已保存到第几条」这种增量游标；而且全量天然幂等，网络重试不会产生重复消息。

**消息过滤规则**：`content.strip()` 为空且没有 `meta` 的消息丢弃（存下来只会在侧栏预览里显示成一片空白）；有 `meta` 的空正文消息保留（那是中止的半句话）。

### 四、一个只有真跑起来才会发现的 bug：并发保存把消息写重了

浏览器验收时点回一条历史会话，**消息全从 4 条变成 8 条，界面上那 4 条完整出现两遍**。

证据是后端日志里每次保存都成对出现 PUT，相隔 3–8 ms。根因两层，缺一不可：

- **前端**：`lastSavedRef` 只在 PUT **成功返回后**才写指纹，请求飞行期间任何一次重渲染都会让保存 effect 认为「这份内容还没存过」再发一条。
- **后端**：`save_conversation()` 是「先 `delete()` 全部消息、再 insert」。两条并发 PUT 在 READ COMMITTED 下，T1 删+插并提交后，T2 的 DELETE 已看不到那 4 行（不在它的快照里），于是 T2 又插自己的 4 行 → 两条都留下。

两端都修：

1. 前端加 `pendingRef` 记「已在飞行中的指纹」，`finally` 与 `catch` 都清。`catch` 里必须清，留着会骗下一轮「已经存过了」而跳过，内容真丢。
2. 后端在 `session.get()` **之前**取事务级咨询锁：`SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))`。选咨询锁而不是 `SELECT ... FOR UPDATE` 的理由：**会话第一次保存时还没有行可锁**；事务结束自动释放，不需要额外解锁路径。

验证：同一 id **同时发 5 条一模一样的 PUT**（`&` + `wait`）→ 5 个全 200、库里仍是 4 条（不修会是 20 条）。

### 五、界面上显示的模型名是假的

用户的原话是「检索和问答不能看调用的模型，或者说看到的模型是错的」。读代码确认，是后者：

`src/lab/api/rag_routes.py` 两处 `SearchResponse(model=settings.embedding_model, ...)` **硬编码**了配置里的默认值。而 `.env` 实配 `EMBEDDING_PROVIDER=local`，真正干活的是 `LocalEmbedder.from_settings()` 用的 `settings.local_embedding_model`。于是界面长期显示 `text-embedding-v3`，实际调的是 `text-embedding-qwen3-embedding-0.6b`。同一处硬编码还在 `src/lab/rag/indexing.py` 的 `_document_meta()` 里——**落库的文档元信息也是脏的**。

根因不在调用点，在协议上：`Embedder` 协议（`src/lab/rag/embedding/base.py`）只有 `dim` / `api_calls` / `embed`，**没有 `model`**，端点拿不到真名只能回头读配置。

修法是把「真名」变成协议的一部分：

- `Embedder` 协议加 `model` 与 `provider` 两个属性，三个实现（DashScope / Local / Hash）各自返回自己实际在用的那个。**这两个属性只能来自对象本身**：调用方可以用 `make_embedder(settings, kind="hash")` 绕过配置，此时 `settings.embedding_provider` 是错的。
- `SearchResponse.model` 改读 `embedder.model`；**`mode=bm25` 时返回 `null`** —— 那次根本没向量化，回一个模型名是撒谎。
- `_document_meta()` 改读 embedder 对象。
- 精排同理：`RerankOutcome` 与 `RerankCallable` 加 `model`，`pipeline.py` 新增 `rerank_model_name(settings)` 走 `_make_client(settings).model` 而不是拼配置字符串（`RERANK_PROVIDER=local` 时真正调用的是 `local_rerank_model`，同一个错）。
- `AskResponse` 加 `embedding_model`，前端元信息行从「模型 `provider / model`」拆成三段：**索引 · 精排 · 生成**。

新增 `GET /v1/index-info`（只读，回 embedding 模型 / 维度 / 精排是否开启与模型名）。为什么要单独一个端点：`/v1/search` 要真检索过一次才有 `model` 字段可用，而信息条需要在「一次都没搜过」时也能把配置说清楚。**刻意不挂 `SessionDep`**——纯配置回显，绑数据库会让「Postgres 没起」变成「看不了索引信息」。

旧数据（已落库的错 meta）不追改：那些文档的向量是对的，只是元信息上写了错名字；重写要重跑全部 embedding，代价与收益不成比例。

### 六、为什么只有问答页能选模型，检索页不能

用户要求「让它可以选择模型」。能做的和不该做的要分开：

**能做：问答页的生成模型可选。** `AskRequest` 加 `model`（可选，`provider/name` 全名），一路透传到 `client.complete(model=...)`。未知模型走已有的 `UnknownModelError` → 422 `unknown_model`，不静默降级。

**不该做：请求级切换 embedding 模型。** `chunks.embedding` 是 `vector(1024)`，存的是某一个特定模型产出的向量。请求时换 embedding 模型，query 向量与库内向量就不在同一个空间里——余弦距离照样给数、接口照样 200、界面照样显示结果，**但排序是噪声**。「看起来正常的错答案」比报错恶劣得多。检索页因此只给**只读信息条**（索引模型 · 维度 · 精排模型 + 一句「换索引模型要重建全部向量」），不给下拉框。

两个 localStorage key 也分开：`lab.selectedModel`（对话）与 `lab.askModel`（问答）。「聊天想用便宜的、问答想用准的」是两个独立决定，共用一个 key 会在对话页换模型时悄悄改掉问答页的选择。

### 七、界面收口

参考图是 LobeChat 的深色截图，用户圈了四处并逐条批注。最终方案（中间讨论过的几版都已作废，这里只记落地的）：

**侧栏一列，自上而下**：品牌 → 「开启新话题」整行动作 → 页面导航（**不带分组标题**：4 个页面分成两组的标题比导航项本身还占地方）→ 「话题 N ▾」区块（按自然日分组，组头可折叠，条目按时间倒序）→ 底部「模型提供商」入口。

**会话列表从对话页自己的一列搬进侧栏**。原来它在对话页里占 224px（`aside w-56`），与「页面导航」是两套坐标系。搬进来之后「话题」与「页面」终于在同一个导航体系里，对话区也从 756px 宽到整屏。代价是**「当前是哪通对话」必须提到侧栏与内容区共同的祖先上**——两者在 `App.tsx` 里是兄弟节点，`useState` 关不住。为此新增 `chat-workspace-context.ts`（契约 + hook）与 `chat-workspace-provider.tsx`（持有者），把 `useChat` / `useChatSessions` / `useModelCatalog` 三份状态拼成一个。

**令牌页按需消失。** 用户要求「把填令牌功能去掉，和提供商配置页重合」，但直接删会自锁死：配了 `API_TOKEN` 之后 401，而界面里无处可填。做法是 `/healthz` 加 `auth_required`，`false` 时设置抽屉里**连 tab 栏都不渲染**（只剩一个 tab 的 tablist 是装饰品，用户会去点它），`true` 时才出现令牌页与顶栏「访问令牌」按钮。

**输入框照参考图重做**：大圆角容器（`rounded-[1.75rem]`、淡填充、无边框，聚焦才描环）、textarea 在上、工具行在下（左边 `⋯` 收「非流式发送」，右边模型选择 + 实心圆形发送键）。空态改成居中 hero，示例变成输入框上方的三个 chip；草稿改成空串——默认预填一句会显示成「9 字」并让发送键亮着，用户会以为是自己打的字。

**助手消息删掉头像与「模型名 + 几秒前」头部行**（用户两次要求）。一条回复只有一个来源，那行信息在整页里重复出现读起来像噪声；模型名与耗时本来就在底部元信息行。

### 八、修掉的两个只有量过才知道的宽度问题

| 现象 | 根因 | 修法 |
|---|---|---|
| 390px 下设置抽屉只铺 3/4 宽（292.7 = 390×0.75） | `ui/sheet.tsx` 内建 `data-[side=right]:w-3/4`，**属性选择器优先级高于普通类**，`className` 里的 `w-full` 被压掉；class 顺序不决定胜负 | 在**自己的组件里**写 `data-[side=right]:w-full!` 提权（尾置 `!`），不动 shadcn 源文件 |
| 宽屏抽屉被钉死在 384px（`sm:max-w-lg` 一直没生效） | 同一个文件里还有 `data-[side=right]:sm:max-w-sm`，属性选择器 + sm 变体双重提权 | 改成 `data-[side=right]:sm:max-w-lg!`。实测 `[role="dialog"]` 从 384 → 512 |
| 会话行标题被两个常驻图标按钮挤到只剩七八个字 | 224px 列里两个按钮占掉 21% 宽度 | 行收敛成「标题 + `⋯` 菜单」，时间与条数进菜单首行。实测标题拿到 184px，`scrollWidth === clientWidth` |

### 九、最终验证

| 项 | 结果 |
|---|---|
| `uv run pytest` | **916 passed**（unit 689 / api 207 / integration 20） |
| 覆盖率 | **95%**（`src/lab` 5,101 语句 / 275 未覆盖），门禁 60% |
| `ruff check` / `ruff format --check` / `mypy` | 全绿，177 文件 |
| `pnpm exec tsc -b --force` | rc=0 |
| `pnpm exec oxlint` | **6 warnings 0 errors**（85 文件 / 116 规则，第三方基线未变） |
| `pnpm build` | `index-*.js` **565.36 kB**（gzip 172.67）+ CSS 123.33 kB |
| `src/lab/api/page.py` | sha256 `852c2c4a…f192` 未变（红线） |
| 前端自动化测试 | **0**（用户明确要求少写测试） |

浏览器实测覆盖：1280 宽 / 390 窄 / 深浅两色 / `auth_required` 两态 / 会话新建-切换-改名-删除 / 检索页信息条 / 问答页模型下拉 / 运行状态页两张图。

### 十、已知局限（本轮新增的）

1. **主 chunk 565 kB 仍超 Vite 的 500 kB 警告阈值。** 消除要按页 `lazy()` 拆包，是另一件事。
2. **8 个 ui 组件装了没用**：`avatar`、`breadcrumb`、`card`、`checkbox`、`item`、`message`、`resizable`、`scroll-area`（32 装 24 用）。`tabs` 这一轮用掉了（设置抽屉）。
3. **对话保存没有乐观锁。** 两个标签页同时编辑同一通对话，后保存的覆盖先保存的。第二期要用 `updated_at` 做 409 检测。
4. **会话列表没有搜索、置顶、归档、标签。**
5. **落库的文档元信息里有旧的错模型名**（见 §五），不追改。
6. **前端零自动化测试**（这条从 W6.5 一直留到现在）。

---

---

## 每周复盘

> 模板见 `02-12周学习路径与方法.md` 1.5 节。新的放最上面。

## W6.5 补 3 周复盘（2026-11-11）
- 本周交付：给对话页补上**持久化**（两张表 + 五个接口，`PUT` 由客户端给 uuid 做全量覆盖、重复调用天然幂等；硬约束是「保存失败不能挡住对话」，`/v1/chat/completions` 仍然完全不碰数据库）；修掉**界面上显示的模型名是假的**这个存在了整整一周的缺陷（根因不在调用点而在 `Embedder` 协议缺 `model` 属性，端点拿不到真名只能回头读配置）；问答页的生成模型可请求级选择，检索页只给只读信息条（换 embedding 模型会让 query 与库内向量不在同一空间，排序变成噪声却照样 200）；界面按参考图收口——多对话管理从对话页自己的一列搬进主导航侧栏、输入框改大圆角容器、令牌页按 `/healthz` 的 `auth_required` 决定要不要出现。916 测试 / 95% 覆盖率 / oxlint 6 warnings 0 errors。
- 简历新增的一句话：为 LLM 控制台的对话加了服务端持久化——两张表五个接口、客户端生成 uuid 的幂等全量覆盖、事务级咨询锁串行化并发保存，并让「保存失败」只影响存档不影响对话本身；同时把「显示的模型名」从读配置改成读真正被调用的对象（`Embedder` 协议补 `model`/`provider`），消除了界面长期显示一个从未被调用过的模型名的问题。
- 最大的卡点及解决方式：**并发保存把消息写重了**。点回历史会话，4 条消息变成 8 条、界面上完整出现两遍；后端日志里每次保存都成对出现 PUT，相隔 3–8 ms。根因两层：前端指纹只在 PUT 成功返回后才写（飞行期间任何重渲染都会再发一条），后端「先 delete 再 insert」在 READ COMMITTED 下两条并发事务互不可见对方刚插的行。两端都修：前端加飞行中指纹守卫，后端在 `session.get()` 之前取 `pg_advisory_xact_lock`（选咨询锁不选 `FOR UPDATE`，因为会话第一次保存时还没有行可锁）。验证方式是同一 id 同时发 5 条相同 PUT，库里必须仍是 4 条。
- 一个 badcase / 失败模式：**界面上的模型名是假的，而且没人发现**。`SearchResponse(model=settings.embedding_model)` 硬编码读配置，而 `EMBEDDING_PROVIDER=local` 时真正干活的是 `local_embedding_model`——界面显示 `text-embedding-v3`，实际调 `text-embedding-qwen3-embedding-0.6b`，落库的文档元信息同样脏。这类错误「看起来完全正常」，只有去比对「配置里写的」与「对象上实际是哪个」才会暴露。修法不是在调用点打补丁，是把真名变成协议的一部分（`Embedder.model` / `provider` 两个属性，三个实现各自返回自己的），并让 `mode=bm25` 时返回 `null` 而不是编一个。
- 一个量化数字：并发保存修复前 5 条并发 PUT 会产生 20 条消息、修后 4 条；前端包 565.36 kB（gzip 172.67），比 W6.5 收口的 911 kB 小 38%；后端 916 测试 / 95% 覆盖率（5,101 语句 / 275 未覆盖）。
- 一个想清楚的事：**「看起来正常的错答案」比报错恶劣**。这一轮两次遇到同一个形状：静默把点名 provider 换成默认厂商（W6.5 补）、检索页能选 embedding 模型（看起来能用，实际排序是噪声）。判断标准不是「能不能实现」，而是「实现之后用户会不会在一个错误的认知里继续工作」。所以检索页只给只读信息条不给下拉，`mode=bm25` 时宁可回 `null` 也不回一个模型名。
- 下周第一件事：W7 Agent 循环（`tool-agent` 新仓库）——先在本仓库 provider 层打通 `tools` 字段，或者直接在新仓库里自己拼 HTTP 请求绕开它（见交接文档的建议）。

## W6.5 周复盘（2026-11-10）
- 本周交付：把单文件 1012 行的原生 JS 调试页重写成 React 19 + Vite 8 + Tailwind 4 + shadcn/ReUI 的四页 SPA（自写 5,778 行 / 38 文件），全链路类型化；手写 SSE 解析器处理心跳注释行、跨 TCP 分块帧、流内错误事件与 `[DONE]` 缺失四种边界；一套外壳同时承载运维看板与对话式界面；可选 `API_TOKEN` 鉴权（`Depends` 而不是 middleware）；`/app` 静态挂载 + Docker 前端 stage；**反查出后端三个字段级契约错误与一个账本漏洞（流式调用从未记账），后者连带改造 provider→router→client→api 四层透传 `on_usage`**。之后加了一层**每请求模型路由**：UI 里登记第三方 OpenAI 兼容网关，provider id 直接当模型前缀，密钥只写不读。860 测试 / 94% 覆盖率 / oxlint 6 warnings 0 errors 不变。
- 简历新增的一句话：为 LLM 网关做了可插拔模型路由——运行期登记第三方 OpenAI 兼容提供商（密钥服务端 0600、GET 只回末 4 位提示）、provider id 即模型前缀、未命中的点名模型返回 422 而不是静默降级到默认厂商；前端同步改造成 React 控制台（手写 SSE 解析处理四种边界），并补了 105 个后端测试守住 94% 覆盖率。
- 最大的卡点及解决方式：**「点名 provider 被静默换掉」**。选中 `acme/model` 后删掉该 provider，请求会静默发给 `.env` 的默认 DeepSeek 并返回 200——用户以为在跟自己的网关对话，账单却记在默认 key 上，没有任何报错。根因是 `FallbackChain._ordered()` 找不到匹配就 `return self.deployments`（这句原本是**为兼容 OpenAI 裸模型名**写的，是好意）。修法分三层：新增 `UnknownModelError`（422）、`_resolve_requested()` 判别「带 `/` 的显式点名」与「裸模型名」、前端发现模型消失就清空选择而不是替用户挑替代品。
- 一个 badcase / 失败模式：390px 下抽屉只铺 3/4 宽。根因是 `ui/sheet.tsx` 内建的 `data-[side=right]:w-3/4`——**属性选择器优先级高于普通类**，`className` 里的 `w-full` 被压掉，而且 class 顺序不决定胜负。修法是在自己的组件里写 `data-[side=right]:w-full!` 提权，不动 shadcn 的源文件。
- 一个量化数字：105 个新测试（754 → 860）；`provider_routes.py` / `custom.py` / `registry.py` / `client.py` 覆盖率都到 **100%**；假上游日志证明密钥是用户填的那把、模型名是剥了前缀的裸名。
- 一个想清楚的事：**静默降级比报错危险**。报错会被看见、会被修；静默降级只会让用户在一个错误的前提下继续工作。同样的判断还出现在「未知模型的成本」上——原来的 `estimate_cost` 对未知模型抛 `ConfigError`，接第三方网关后必然 502；改成 `try_estimate_cost()` 返回 `(0.0, False)`，账本记 0 但明确标记「未知」，比崩掉好，也比编一个数好。
- 下周第一件事：W7 Agent 循环——先在 P1 的 provider 层打通 `tools`（`LLMRequest` 目前完全没有这个字段）。

## W6 周复盘（2026-11-08）
- 本周交付：把「能检索」变成「可测量」。120 条标注评测集（4 类型 / 72 gold / 四道机器校验）、四模式检索基线、生成质量指标 + 自写双评判官、12 组粒度×组合实验矩阵、两个真实痛点（表格私用区码点、拒答双信号）、正式评测报告 303 行。**七个 commit 里五个的第一版是错的**，全部是尺子的问题不是系统的问题。
- 简历新增的一句话：为 RAG 系统建了一套可复现的评测装置——120 条人工标注集、LLM-judge 双评 + 20 条人工校准、跨 chunk_size 的内容覆盖率口径，据此定位到混合检索 + 精排把 Recall@5 从 0.7895 提到 0.9421（+15.3pp / 21 倍延迟），并推翻了自己上一周「精排无用」的结论（那是候选池只有 5 条造成的装置缺陷）。
- 最大的卡点及解决方式：**判官把引用编号打乱了**——`_format_chunks` 打乱资料顺序后**按新位置重编号**，判官看到的 `[2]` 是另一段内容，于是把正确引用判成「张冠李戴」，multi_hop faithfulness 只有 0.2083。修法是编号钉在内容上、只打乱展示顺序，**一行代码，0.2083 → 0.8000**。
- 一个 badcase / 失败模式：**「精排只 +7~13pp」是我的装置 bug**。内证是精排组合的 Cov@10 与同档不精排完全相同（400 档都是 0.9117）——结构上只能说明精排没在更大池子里挑。根因 `run_spec` 里 `hybrid_search(..., top_k=DEPTH)` 无条件取 10。**这正是 W5「精排零提升」的同一种错误，我在自己的新装置上又重演了一次。**
- 一个量化数字：`chunk_size=400` vs `800` 的 Recall@5 是 0.9384 vs 0.9421（差 0.4pp，噪声级），但 800 每问多塞 1068 字（+39%）→ 默认 400 站得住。**不是「没测过」，是「测过之后发现不值」。**
- 一个想清楚的事：**审校工具本身不可靠时，它给的「可疑清单」是负资产**。标注审校脚本迭代四轮：v1 报 10 条可疑 → v2 涨到 45 → v3 降到 9 → v4 是 0。v2 那 45 条绝大多数是我自己的正则写得比正文还严，看起来在挑错，实际上在制造工作。
- 下周第一件事：W6.5 把调试页重写成 React 控制台（前端零自动化测试是最大缺口）。

## W5 周复盘（2026-11-04）
- 本周交付：检索侧补齐——中文 BM25（CJK bigram + `chunk_terms` 196,427 行）、RRF 混合检索（k=60）、`qwen3-rerank` 精排（20 候选 / 287ms / 五路降级）、`POST /v1/ask` 强制引用 + 低置信拒答（距离阈值 0.55）+ 多轮指代改写，调试页加问答卡。**实际投入 2 小时 26 分**，7 条 commit、88 个文件操作、+7,061/−98 行；测试 392 → 564、覆盖率 93.26% → 93.98%。
- 简历新增的一句话：为 RAG 服务加了混合检索与精排链路——CJK bigram 中文 BM25 落在 Postgres 行式词频表上（196k 行）、RRF 融合三模式可切换、cross-encoder 精排带五路降级，答案强制引用且低置信时零 token 拒答，支持多轮指代改写。
- 最大的卡点及解决方式：Postgres 侧**没有任何中文分词扩展**（镜像里只有 `pg_trgm` / `unaccent`，容器里 `apt-cache search` 也找不到 zhparser / pg_bigm / pgroonga）。三条路只有一条可行：自建镜像编 SCWS（贵且给的还是 `ts_rank` 不是 BM25）、用 `tsvector`（存的是规范化词位，读不出原始 `tf`，算不了 BM25）、**自己在应用层做 CJK bigram + 把词频落在行式表里**。选了第三条。
- 一个 badcase / 失败模式：**「精排零提升」这个结论是假的那个时候我就该怀疑装置。** 6 条 query、gold 还是循环论证（gold 来自检索结果本身）、候选池只有 5 条——三个因素任一个都足以让精排无事可做。我当时的记录写的是「精排没有用」，一周后才被 120 条评测集推翻。**教训：样本量小到一定程度时，「没有效果」和「测不出来」是不可区分的。**
- 一个量化数字：中文 bigram 的代价——1587 切片产生 **196,427 行词频（20 MB）**，回填耗时 8,631 ms；精排平均 287ms/次、约 ¥0.003/次。
- 一个想清楚的事：**引用必须由后端造**。让模型直接输出「文件名 + 页码」，它一定会编；只让它写 `[n]`，编号到片段的映射、越界检测、未引用检测全在后端，才可能做到 `citation hit = 0.9787`（W6 实测）。
- 下周第一件事：W6 造评测集——6 条 query + 循环论证的 gold 不能当证据。

## W4 周复盘（2026-11-04）
- 本周交付：RAG 数据侧全套——pgvector schema + Alembic、PDF/Office/图片三种解析器统一成一个文档模型、四条清洗规则、标题驱动切分（表格独立成块）、批量 embedding + 缓存 + 幂等入库、`POST /v1/documents` + `GET /v1/search`、检索调试页第五个 tab。21 份真实文档 / 633 页 / 905,036 字符 → **1587 个切片**、0 空向量。**开工前先冻结了 D1–D9 九条决策**（`docs/decisions-w4.md`）。
- 简历新增的一句话：实现了一条可复现的 RAG 数据链路——三种格式解析到统一文档模型、标题驱动切分保结构、`text-embedding-v3` 批量向量化（1587 切片 / 337k tokens / 92s / ¥0.17）、pgvector HNSW 索引，检索结果带文件名与页码溯源。
- 最大的卡点及解决方式：没有 DashScope key 时只能用 `hash` 替身跑通链路，但**替身会给出「管道是通的」这个假安全感**。拿到 key 后做了全量重灌 + 前后对照：同一批 6 条 query 的 top-1 平均余弦距离 **0.896 → 0.391**，文件级命中 **0/6 → 5/6**。hash 向量的距离全挤在 0.88–0.91，等于在 1587 条里随机抽。**从此把「验收数字一律用真实向量」写成约定。**
- 一个 badcase / 失败模式：第 4 条 query（「住房公积金的缴存比例怎么定」）落到央行报告的**贷款利率表**——主题相邻但没答到。这类「检索本身没错、但答案不对」的失败在 W4 无解，要等 W5 的 rerank 和 W6 的评测集才治得好。它的价值在于：这是「相关 ≠ 正确」的第一例。
- 一个量化数字：全量重灌 **166 次请求 / 337,128 tokens / 92.2s / ≈¥0.17**（`EMBEDDING_BATCH_SIZE=10` 是 DashScope 硬上限）；单进程吞吐 ≈17 切片/秒；改 `chunk_size` 必须整份重算——「参数改了要重灌」在这里兑现成钱和时间。
- 一个想清楚的事：**这些参数一旦灌完数据就极难改，所以决策必须在写第一行代码之前冻结。** 切片长度、切分策略、embedding 模型、索引参数、表结构——五件事里有四件没有「渐进式改进」这回事。
- 下周第一件事：W5 检索侧——纯向量对语义改写几乎无能为力，得加关键词那一路。

---

## W3 周复盘（2026-10-31）
- 本周交付：把 W2 的 HTTP 外壳升级成**网关**——重试白名单 + 指数退避 jitter、熔断三态 + 半开单探针、并发闸门（8 并发 / 5s 排队 → 503）、连接与读超时拆分、fallback 链、成本账本（`/admin/usage`）、Prometheus 三指标（`/metrics`）、单行 JSON 日志（`request_id` 贯穿）、SSE 首块预取 + 心跳 + 断连关闭；工程侧补了测试分层、覆盖率棘轮、respx 传输层测试、六步真实冒烟、Docker 多阶段 + compose、CI 两个 job + pre-commit，最后把演示页扩成 M1 四 tab 并补 `/admin/resilience`。127 个测试 / 93.66% 覆盖率。
- 简历新增的一句话：为 LLM 网关设计了「重试 / 熔断 / 并发闸门」三层降级与按 token 的成本核算和 Prometheus 可观测，127 个测试覆盖 93% 代码，`docker compose up` 一键起 app + pgvector + redis，GitHub Actions 全绿。
- 最大的卡点及解决方式：**CI 首跑就红了 8 个测试**——不是 CI 配错，是测试依赖了我本机 gitignore 的 `.env`。修法是在 `tests/conftest.py` 的 import 期 `setdefault` 一个假 key（不能用 fixture，`get_settings()` 有 `lru_cache`），并用"移走 `.env` + 清空环境变量"复现（修前 8 failed → 修后 8 passed）。
- 一个 badcase / 失败模式：过载时如果让 `ConcurrencyLimitError` 继承 `ProviderError`，重试层会把它当上游错误重试 3 次，把压力放大三倍 → 让它独立成一种错误，直接 503。
- 一个量化数字：一次 33 token 的调用 `cost=$0.0000324`；镜像从 1603.4 MiB 降到 227.9 MiB（-85.8%），其中换 slim 基础镜像贡献 1358.6 MiB、多阶段只贡献 16.9 MiB。
- 一个想清楚的事：**失败要分类**。偶发 → 重试；持续 → 熔断 + fallback；过载 → 并发闸门。用同一个手段解决三类问题，会把一种故障变成三种。
- 下周第一件事：W4 RAG——pgvector 检索（compose 已预置 `pgvector/pgvector:pg16`，扩展 0.8.7 可用）、流式补 token 记账、M5 用 locust 跑 100 QPS 限流压测。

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

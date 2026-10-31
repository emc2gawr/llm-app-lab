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

---

## 每周复盘

> 模板见 `02-12周学习路径与方法.md` 1.5 节。新的放最上面。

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

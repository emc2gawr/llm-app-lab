# 我的实现 vs LiteLLM（对照表）

> 为什么有这个文件：交接文档要求「讲新模块时先指出 LiteLLM 里对应的是什么，再讲自己的简化实现」。
> 「对应」不能只是一个名字，必须能点开源码验证，所以每行都带 `文件:行号`。
> 基线：`/home/dev/code/refs/litellm`，HEAD `a44e44b9`，`pyproject.toml` version `1.109.0`。
> 更新日期：2026-10-31（W3-D4）

## 一句话结论

LiteLLM 是**多 provider 协议翻译 + 多部署路由**的 SDK/Proxy；我是**单协议族（OpenAI 兼容）+ 单部署链路**的网关。所以它把复杂度花在「翻译层」，我把复杂度花在「失败语义」上。**没有照抄任何一段源码**，参数和结构都是自己推的；下面每一条都标注了「我多了什么 / 它多了什么」。

## 速查表

| 设计点 | 我的实现 | LiteLLM | 关系 |
|---|---|---|---|
| Provider 抽象 | `src/lab/providers/base.py:80` / `:84`（2 个抽象方法） | `llms/base_llm/chat/transformation.py:243-431` `BaseConfig`（6 个抽象方法） | 它的翻译层更细，我砍到 2 个 |
| 模型名路由 | `providers/registry.py:24` `parse_model("provider/model")` | `litellm_core_utils/get_llm_provider_logic.py` `get_llm_provider`（344 处引用） | 同思路，它按前缀+启发式猜 |
| 多部署 fallback | `core/router.py:48` `FallbackChain` | `router.py:1287 class Router` | 我只有一条降级链 |
| 重试 | `core/retry.py:25` `RetryPolicy` / `:43` `call_with_retry` | `router.py:880 retriable = litellm.should_retry(status_code)`；`router.py:9569 should_retry_this_error` | 都按可重试性分类 |
| 熔断 | `core/resilience.py:39` `CircuitBreaker`（三态 + 单探针） | `router_utils/cooldown_handlers.py:261 _is_cooldown_required` + `router.py:1490 allowed_fails` / `:1492 cooldown_time` | **机制不同，见下文** |
| 并发控制 | `core/resilience.py:158` `ConcurrencyLimiter`（固定 8 + 排队 5s） | `integrations/adaptive_concurrency.py`（自适应） | 我固定阈值，它动态 |
| 超时 | `core/config.py:31-33`（connect/read 拆开） | `main.py` 多处 `timeout=timeout` 单值透传 | 我显式拆，它交给 SDK |
| SSE 上游关闭 | `api/main.py:288` `ClosingStreamingResponse` | `proxy/common_request_processing.py:1027 _UpstreamClosingStreamingResponse` | 同问题同解法，我的实现更短 |
| SSE 心跳 | `api/main.py:20-21` 设计说明、`:339 keepalive_interval`（15s） | `proxy/common_utils/sse_keepalive.py:45 wrap_sse_stream_with_keepalive_pings` | 同思路 |
| 成本核算 | `core/cost.py:65 estimate_cost` + `data/pricing.json` | `cost_calculator.py:414 cost_per_token` / `:1586 completion_cost`；`utils.py:7442 get_model_info` | 我价格表是数据文件，它是内置模型目录 |
| 指标 | `core/metrics.py:74` 手写 text exposition（192 行） | `integrations/prometheus.py:506` 用官方 `prometheus_client` | 我零依赖，它功能全 |
| 可观测日志 | `core/logging.py:47 JsonFormatter` | `integrations/` 下一整套 callback（Slack/OTel/S3…） | 我只做 JSON 一行一条 |
| 测试策略 | `tests/integration/test_http_semantics.py` 用 respx | `pyproject.toml:222 respx==0.22.0`，349 个测试文件用它 | 同工具，见下文 |
| 覆盖率门禁 | `pyproject.toml` `fail_under = 60` | **无** `fail_under`；改用 mutmut + `mutate_only_covered_lines=true` | 见下文 |

## 逐项差异（面试会追问的五个）

### 1. Provider 抽象：我只有 2 个抽象方法，它要 6 个

- **我的**：`base.py:80 def build_request(req) -> tuple[url, headers, body]`（纯函数，不碰网络）+ `:84 def parse_response(data, req) -> LLMResponse`。`complete` (`:100`) 和 `complete_stream` (`:128`) 有默认实现，子类不用重写。
- **它的**：`BaseConfig` 六个抽象方法 —— `get_supported_openai_params`(`:244`) / `map_openai_params`(`:294`) / `validate_environment`(`:304`) / `transform_request`(`:371`) / `transform_response`(`:402`) / `get_error_class`(`:431`)。
- **为什么差 4 个**：它的核心价值是**协议翻译**——同一句 `temperature` 在 Anthropic/Vertex/Bedrock 上字段名和取值范围都不同，所以必须把「声明支持哪些参数 / 怎么映射 / 怎么校验环境 / 错误怎么归类」拆成独立的钩子。我只有 OpenAI 兼容一族（DeepSeek 直接继承 `OpenAICompatProvider`），没有第二套方言要翻译，所以合并成「造请求 + 解响应」两步。
- **代价（面试要主动说）**：一旦要接 Anthropic 原生协议，我这个 `build_request` 会变成几百行的 if-else，必须退回 LiteLLM 的分法。这不是「更简洁」，是「只适用于单协议族」。

### 2. 熔断：我的三态探针，它的定时冷却 —— 这条最容易说错

- **我的**：`resilience.py:39` `CircuitBreaker`，`CLOSED --连续 3 次失败--> OPEN --30s--> HALF_OPEN`，半开期 `:89 if key in self._probe_in_flight` 只放一个探针，成功才回 CLOSED。
- **它的**：**没有半开探针**。`grep -rn "half_open\|probe" cooldown_handlers.py cooldown_cache.py` = 空。它是 `router.py:1490 allowed_fails`（失败 N 次进冷却）+ `:1492 cooldown_time`（秒），时间到自动恢复，且**按 status 分类**判定：`cooldown_handlers.py:261 _is_cooldown_required` 里 429/401/402/408/404 冷却、其余 4xx 不冷却、`ignored_strings: Final = ["APIConnectionError"]` 连接错误不冷却；更细的还有 `AllowedFailsPolicy` 可按异常类型配不同容忍度。
- **差异两面**：我多一个探针（避免冷却一结束就把流量全倒回去）；它多一层粒度（按错误类型决定「该不该冷却」）。
- **我因此承认的局限**：我的熔断**不分错误类型**，一次 401（配置错）和一次 504（上游抖动）权重一样。这是已知限制，`docs/progress.md` 里写着。
- **面试怎么说**：「我的熔断是 Hystrix 那套三态；LiteLLM 的对应物是 cooldown，它是定时恢复、没有半开探针，但它在『该不该冷却』上比我细。我选择三态是因为我不想让一个刚恢复的下游被全量流量冲垮；它选择定时是因为它要管几百个 deployment，按类型配策略比探针更可运维。」

### 3. 重试：思路一致，粒度不同

- **我的**：`retry.py:25` `RetryPolicy.retry_on` = 白名单元组（Timeout / RateLimit / ProviderServer / Connection），`delay_for` (`:37`) = `min(8, 0.5*2^(n-1))` + jitter，`call_with_retry` (`:43`) 返回 `(结果, 实际尝试次数)`。
- **它的**：`router.py:880 retriable: Final = litellm.should_retry(status_code)`；`router.py:9569 def should_retry_this_error(...)`；流式单独一条 `:7057 _stream_should_retry`。
- **差异**：它按 `status_code` 判，我按异常类型判。原因是我在 `providers` 层已经把 HTTP 状态码映射成异常了（`openai_compat.py`），重试层不该再知道 HTTP；它保留 status_code 是因为要在 SDK 层同时处理几十种 provider 的非 HTTP 异常。
- **共同点**：都是白名单不是黑名单——「不认识的错误不重试」，这是安全默认值。

### 4. 指标：我用官方库能省 190 行，但故意没引

- **我的**：`metrics.py:74` `MetricsRegistry`，`:132 def render()` 手写 Prometheus text 格式（`# HELP` / `# TYPE` / `_bucket` / `_sum` / `_count`），`DEFAULT_BUCKETS`(`:25`) 12 档，全文 192 行。
- **它的**：`integrations/prometheus.py:506 from prometheus_client import Counter, Gauge, Histogram`，还用 `CollectorRegistry` + `multiprocess` 做多进程聚合；`prometheus_metrics_endpoint.py:3` 用 `prometheus_client.make_asgi_app` 直接当 ASGI app 挂载。
- **为什么我不用**：多一个运行时依赖，而我要的只是三类指标；手写 192 行换来「每个标签、每个桶都能讲清来源」。
- **代价**：不支持多进程（`uvicorn --workers 4` 下每个进程各自计数，Prometheus 抓到的数字会互相覆盖），也不支持 exemplar / native histogram。**生产环境该用官方库**——这一点必须主动承认，不能把「手写」说成优点。

### 5. 测试策略：都用 respx，但覆盖率门禁它不用

- **respx**：`pyproject.toml:222 respx==0.22.0`；`grep -rl 'import respx' tests` = **349** 个文件（248 个用 `respx_mock` 参数注入、60 个用 `@respx.mock` 装饰器）。helper：`tests/unit/llms/sail/helpers.py:28 def sent_body(route: respx.Route) -> dict[str, object]: return json.loads(route.calls.last.request.content)` —— 和我 `test_http_semantics.py:76 def json_body(request)` 是同一个东西（我是先写的，写完才看到它也叫这个名字）。
- **它的额外一层**：VCR 录放（`tests/VCR_TESTING.md`），首跑真实调用录到 Redis，TTL 24h。**坑**：respx 和 vcrpy 都 patch 同一个 httpx transport，所以有冲突；doc 说冲突文件由 `_RESPX_CONFLICTING_FILES` 排除，但本地 HEAD 全仓只有 `VCR_TESTING.md:17` 提到这个名字，代码里已不存在，`tests/conftest.py` 也不存在 —— 文档滞后于代码的活标本。
- **传输层边界**：它有 aiohttp 传输层，respx 拦不到，所以 5 个测试文件手动 `monkeypatch.setattr(litellm, "disable_aiohttp_transport", True)`。我没有 aiohttp 层，所以没这个坑——但这也说明「respx 能拦到」是有前提的，不是无条件的。
- **覆盖率**：它 `grep -rn "cov-fail-under\|fail_under"` = **0 命中**，改用 mutation testing（`.github/workflows/mutation-test.yml` + `[tool.mutmut]`，`mutate_only_covered_lines = true`）。注释原话：「The score now reads as 'mutation score over covered code' — pair with a line-coverage number when reporting.」我的 60% 是**防倒退棘轮**，不是质量刻度；真要衡量测试有效性得看 mutation score。

## 我明确没做的（不做 = 有理由，不是漏了）

| 没做 | 理由 |
|---|---|
| 多 provider 协议翻译（Anthropic/Vertex 原生） | 只为面试准备 P0，单协议族够讲清「抽象层边界」；接第二套反而是 W4+ 的活 |
| VCR 录放测试 | 需要 Redis + 会随上游漂移失效；respx 已经能覆盖我要断言的 HTTP 语义 |
| 多进程指标聚合 | 同 #4，承认局限比半成品实现更诚实 |
| mutation testing | 成本高（mutmut 全仓要跑很久）；先用覆盖率棘轮，D6 复盘再评估 |
| 自适应并发 | `integrations/adaptive_concurrency.py` 我只看到文件存在，没读实现；W3 用固定阈值 + 排队超时已经能演示「不把下游打垮」 |

## 怎么用这份文件

1. 讲任何一个模块之前，先翻到对应行，说「LiteLLM 里对应的是 X，位置在 `文件:行号`，我简化成了 Y，差别是 Z」。
2. 面试官追问「为什么不用 LiteLLM」→ 答「它是 SDK+Proxy 全家桶，我要的是一个能讲清每行代码的网关；依赖它我就没法解释成本核算和熔断细节，而这两块恰恰是岗位要求的」。
3. 任何一行如果哪天在仓库里搜不到了（比如它重构了函数名），就把这行改成「已失效」而不是删掉——**记录过期本身就是信息**。

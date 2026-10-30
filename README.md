# llm-app-lab

一个仓库走完 W1–W3：`llm-cli`（命令行）→ FastAPI 服务（HTTP）→ `llm-gateway`（统一网关）。

## 快速开始

```bash
uv sync
cp .env.example .env      # 填入 DeepSeek API key

# 命令行调用
uv run llm-cli chat "用一句话解释什么是幂等。"

# 带参数
uv run llm-cli chat "写个快排" --model deepseek/deepseek-flash --temperature 0.3 --max-tokens 200

# HTTP 服务（W2）
uv run uvicorn lab.api.main:app --host 0.0.0.0 --port 8000 --reload
# 浏览器打开 http://127.0.0.1:8000/ （D5 打字机页面）
# Swagger UI：http://127.0.0.1:8000/docs
```

## 结构

```
src/lab/
├── cli.py                 # llm-cli 命令行入口
├── core/
│   ├── config.py          # pydantic-settings 统一配置
│   ├── errors.py          # AppError 异常体系（config/provider/timeout/rate-limit/5xx/connection）
│   ├── logging.py         # 统一日志
│   ├── cost.py            # Usage + estimate_cost（价格表在 data/pricing.json）
│   ├── retry.py           # RetryPolicy + call_with_retry（只重试可重试异常）
│   ├── router.py          # Deployment + CooldownRegistry + FallbackChain
│   └── client.py          # LLMClient：provider + retry + fallback + 成本
├── providers/
│   ├── base.py            # LLMRequest / LLMResponse / BaseProvider（2 个抽象方法）
│   ├── openai_compat.py   # OpenAI 兼容协议
│   ├── deepseek.py        # DeepSeek（继承 OpenAICompatProvider）
│   ├── mock.py            # 不联网的测试用 provider
│   └── registry.py        # parse_model("provider/model") + 注册表
└── api/
    ├── main.py            # create_app + 路由（/healthz、/v1/chat/completions、/v1/extract、/）
    ├── schemas.py         # ChatCompletion / Extract 的 Pydantic 请求响应模型
    ├── deps.py            # get_client Depends 注入（测试可替换）
    ├── errors.py          # 统一错误体 + 全局异常处理器
    ├── middleware.py      # RequestIdMiddleware + AccessLogMiddleware
    └── page.py            # D5 单页打字机演示页面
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
data: [DONE]
```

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

### 测试与冒烟

```bash
uv run pytest -q                 # 80 个测试（W1 + W2）
uv run ruff check src tests
uv run mypy src tests
bash scripts/smoke_w2.sh         # 启动 uvicorn + curl 全链路冒烟（会真实调用 DeepSeek）
```

## 常用命令

```bash
uv run pytest -q          # 80 个测试
uv run ruff check .       # 代码检查
uv run mypy src tests     # 类型检查
```

## 进度

| 周 | 内容 | 状态 |
|---|---|---|
| W0 | 环境 + 骨架 + 首次调用 | 完成 |
| W1 | 类型注解 / asyncio / 日志配置异常 / ruff+mypy+pytest / llm-cli | 完成 |
| W2 | FastAPI + SSE + 结构化输出 | 进行中（D1–D5 完成，D6 待做） |
| W3 | 重试熔断降级 + token 成本 + Docker + CI | 未开始 |

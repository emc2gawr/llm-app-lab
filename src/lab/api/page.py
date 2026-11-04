"""W2-D5 / W3-D6：一个页面演示 M1 的五个验收点。

页面不引入任何前端工具链（没有 React、没有构建步骤、没有 node_modules），
整个前端就是一个字符串常量——因为这份项目的目标是证明「后端能跑、能被验证」，
不是做 UI 产品。课程文档的口径也是「一个 HTML + fetch 渲染流式结果，不要做 UI 设计」。

前四个 tab 对应 M1 验收清单，第五个是检索与问答台（W4 检索 + W5 问答）：
1. 对话：`POST /v1/chat/completions`，`stream=true` 用 `ReadableStream` 逐块读取 SSE；
2. 抽取：`POST /v1/extract`，看四层防线给出的结构化结果；
3. 运行状态：读 `/metrics`、`/admin/usage`、`/admin/resilience` 三份进程内状态；
4. M1 对照：把五条验收点、本页怎么演示、命令行怎么验证写成一张表。
5. 检索调试（W4-D6）：上传文档 → 入库 → 向量检索，每条命中带文件名 / 页码 / 章节溯源；
6. 问答（W5-D4/D5）：`POST /v1/ask` 生成带强制引用的答案，低置信直接拒答（不编）；
   带 `session_id` 追问会先用 LLM 改写指代（"那第二点呢" → 完整问题），改写结果落库便于归因。

两处刻意的取舍：
- 状态页轮询自己会在 `requests_total` 里留下 `/admin/*` 行，表格里把它们过滤掉，
  否则「统计页面本身」会持续污染演示数字（这本身也是 path 基数问题的一个注脚）；
- 熔断状态只读展示，不做「一键制造失败」的演示端点——往生产代码里塞故障注入开关，
  比少一个演示按钮的代价大。
"""

INDEX_HTML: str = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>llm-app-lab · SSE 打字机与 M1 演示</title>
  <!-- 内联 favicon：省一个静态文件，也避免浏览器每次打 /favicon.ico 报 404。 -->
  <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Crect width='16' height='16' rx='3' fill='%23111'/%3E%3C/svg%3E">
  <style>
    :root {
      --bg: #fbfbfd; --fg: #1c1c1e; --muted: #6b6b70; --line: #e3e3e8;
      --card: #ffffff; --code: #f4f4f7; --accent: #2f6fed;
      --ok: #12805c; --warn: #9a6700; --bad: #c4314b;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #101013; --fg: #ececf1; --muted: #9a9aa2; --line: #2a2a31;
        --card: #17171b; --code: #1e1e24; --accent: #7aa2ff;
        --ok: #4ec9a0; --warn: #e0b252; --bad: #ff7d93;
      }
    }
    * { box-sizing: border-box; }
    body {
      max-width: 1000px; margin: 40px auto 72px; padding: 0 20px;
      font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
      color: var(--fg); background: var(--bg); line-height: 1.55;
    }
    h1 { font-size: 22px; margin: 0 0 4px; letter-spacing: -0.01em; }
    h2 { font-size: 15px; margin: 0 0 10px; }
    .lead { color: var(--muted); font-size: 13px; margin: 0 0 20px; }
    .pill {
      display: inline-flex; align-items: center; gap: 6px; font-size: 12px;
      border: 1px solid var(--line); border-radius: 999px; padding: 3px 10px;
      background: var(--card); color: var(--muted);
    }
    .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--muted); }
    .dot.ok { background: var(--ok); } .dot.bad { background: var(--bad); }
    header { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
    nav.tabs { display: flex; gap: 6px; flex-wrap: wrap; margin: 18px 0 18px; }
    .tab {
      font: inherit; font-size: 13px; cursor: pointer; color: var(--muted);
      background: var(--card); border: 1px solid var(--line); border-radius: 8px;
      padding: 7px 13px;
    }
    .tab.active { color: var(--fg); border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent) inset; }
    .panel { display: none; } .panel.active { display: block; }
    label { display: block; font-size: 12px; color: var(--muted); margin: 14px 0 6px; }
    textarea {
      width: 100%; padding: 10px; font: inherit; font-size: 13px; color: var(--fg);
      background: var(--card); border: 1px solid var(--line); border-radius: 8px; resize: vertical;
    }
    textarea.mono, pre { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
    .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 10px; }
    button {
      font: inherit; font-size: 13px; cursor: pointer; padding: 8px 15px;
      background: var(--card); color: var(--fg); border: 1px solid var(--line); border-radius: 8px;
    }
    button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
    button:disabled { opacity: .5; cursor: default; }
    .status { font-size: 12px; color: var(--muted); min-height: 18px; margin-top: 8px; word-break: break-all; }
    .out {
      white-space: pre-wrap; background: var(--code); border: 1px solid var(--line);
      border-radius: 8px; padding: 12px; min-height: 90px; font-size: 13px; margin: 10px 0 0;
    }
    #chat-output::after { content: "▍"; animation: blink 1s step-start infinite; }
    #chat-output.done::after { content: ""; }
    @keyframes blink { 50% { opacity: 0; } }
    .meta { font-size: 12px; color: var(--muted); margin-top: 8px; }
    .meta code { color: var(--fg); }
    .grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
    @media (max-width: 760px) { .grid { grid-template-columns: 1fr; } }
    .card {
      background: var(--card); border: 1px solid var(--line); border-radius: 10px;
      padding: 14px; overflow-x: auto;
    }
    td code.inline { word-break: break-all; }
    #usage-body table, #metrics-body table { min-width: 100%; }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td { text-align: left; padding: 5px 6px; border-bottom: 1px solid var(--line); vertical-align: top; }
    th { color: var(--muted); font-weight: 500; }
    tr:last-child td { border-bottom: 0; }
    td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
    .kv { display: flex; justify-content: space-between; gap: 10px; font-size: 12px; padding: 3px 0; }
    .kv span:first-child { color: var(--muted); }
    code.inline { background: var(--code); border-radius: 4px; padding: 1px 5px; font-size: 12px; }
    .badge {
      display: inline-block; font-size: 11px; padding: 1px 7px; border-radius: 999px;
      border: 1px solid currentColor;
    }
    .badge.closed { color: var(--ok); } .badge.half_open { color: var(--warn); } .badge.open { color: var(--bad); }
    .hint { font-size: 12px; color: var(--muted); margin-top: 10px; }
    .empty { font-size: 12px; color: var(--muted); padding: 6px 0; }
    #m1 table td:first-child { font-weight: 600; width: 22%; }
    input[type="file"] { font: inherit; font-size: 13px; color: var(--muted); max-width: 100%; }
    input[type="number"] {
      font: inherit; font-size: 13px; color: var(--fg); background: var(--card);
      border: 1px solid var(--line); border-radius: 8px; padding: 7px 9px;
    }
    .hit {
      background: var(--card); border: 1px solid var(--line); border-radius: 10px;
      padding: 12px 14px; margin-top: 10px;
    }
    .hit-head {
      display: flex; gap: 10px; align-items: baseline; flex-wrap: wrap;
      font-size: 12px; color: var(--muted);
    }
    .hit-head .rank { font-weight: 600; color: var(--fg); }
    .hit-head .score { margin-left: auto; color: var(--ok); font-variant-numeric: tabular-nums; }
    .hit-text { font-size: 13px; margin-top: 8px; white-space: pre-wrap; }
    .hit-text mark { background: transparent; color: var(--accent); font-weight: 600; }
    .tag {
      font-size: 11px; border: 1px solid currentColor; border-radius: 999px;
      padding: 1px 7px; color: var(--accent);
    }
  </style>
</head>
<body>
<header>
  <div>
    <h1>llm-app-lab</h1>
    <p class="lead">M1 验收演示：流式对话 · 结构化抽取 · Prometheus 指标 · 成本账本 · 熔断与并发闸门</p>
  </div>
  <div class="pill" id="health"><span class="dot"></span><span>检测中…</span></div>
</header>

<nav class="tabs">
  <button class="tab active" data-tab="chat">① 对话（SSE）</button>
  <button class="tab" data-tab="extract">② 结构化抽取</button>
  <button class="tab" data-tab="ops">③ 运行状态</button>
  <button class="tab" data-tab="m1">④ M1 验收对照</button>
  <button class="tab" data-tab="rag">⑤ 检索与问答（RAG）</button>
</nav>

<!-- ---------------------------------------------------------------- 对话 -->
<section class="panel active" id="panel-chat">
  <label for="prompt">提示词</label>
  <textarea id="prompt" rows="3">用一句话介绍你自己</textarea>
  <div class="row">
    <button class="primary" id="send-stream">发送（流式）</button>
    <button id="send-once">发送（非流式，带 token 与成本）</button>
  </div>
  <div class="status" id="chat-status"></div>
  <pre class="out" id="chat-output"></pre>
  <div class="meta" id="chat-meta"></div>
  <p class="hint">流式路径只吐文本，不在服务端记账；想看 token 与成本请用非流式按钮（这是 W3 的已知限制）。</p>
</section>

<!-- ---------------------------------------------------------------- 抽取 -->
<section class="panel" id="panel-extract">
  <label for="extract-text">原文</label>
  <textarea id="extract-text" rows="2">张三今年 28 岁，住在杭州，是一名后端工程师。</textarea>
  <label for="extract-schema">目标 JSON Schema（请求字段名是 <code class="inline">schema</code>）</label>
  <textarea class="mono" id="extract-schema" rows="14">{
  "type": "object",
  "properties": {
    "name": {"type": "string", "description": "姓名"},
    "age": {"type": "integer", "description": "年龄"},
    "city": {"type": "string", "description": "城市"},
    "job": {"type": "string", "description": "职业"}
  },
  "required": ["name", "age"]
}</textarea>
  <div class="row">
    <button class="primary" id="extract-run">抽取</button>
    <button id="extract-bad">抽取（含糊原文，看 schema 的边界）</button>
  </div>
  <div class="status" id="extract-status"></div>
  <pre class="out" id="extract-output"></pre>
  <p class="hint">
    当前只把 JSON Schema 的 <code class="inline">type</code> / <code class="inline">required</code>
    映射成 Pydantic 字段，<code class="inline">minLength</code>、<code class="inline">minimum</code>
    这类约束还没实现。所以「含糊原文」会拿到
    <code class="inline">{"name": "", "age": 0}</code>：类型合法、语义为空，
    四层防线不会报错——这是 W4 要给 schema 补约束的原因，不是模型的问题。
  </p>
</section>

<!-- ------------------------------------------------------------ 运行状态 -->
<section class="panel" id="panel-ops">
  <div class="row" style="margin-top:0">
    <button id="refresh-ops">刷新</button>
    <span class="status" id="ops-status"></span>
  </div>
  <div class="grid" style="margin-top:12px">
    <div class="card">
      <h2>指标 <code class="inline">/metrics</code></h2>
      <div id="metrics-body"></div>
    </div>
    <div class="card">
      <h2>成本账本 <code class="inline">/admin/usage</code></h2>
      <div id="usage-body"></div>
    </div>
    <div class="card">
      <h2>熔断与并发 <code class="inline">/admin/resilience</code></h2>
      <div id="res-body"></div>
    </div>
    <div class="card">
      <h2>日志追踪</h2>
      <div id="trace-body"></div>
    </div>
  </div>
  <p class="hint">
    指标表格已过滤本页自己的 <code class="inline">/admin/*</code> 轮询：否则每 4 秒一次的刷新
    会持续改写 <code class="inline">requests_total</code>，演示数字永远在变。
  </p>
</section>

<!-- ------------------------------------------------------------ M1 对照 -->
<section class="panel" id="panel-m1">
  <div class="card" id="m1">
    <table>
      <thead><tr><th>M1 验收点</th><th>本页怎么演示</th><th>命令行怎么验证</th></tr></thead>
      <tbody>
        <tr>
          <td>compose 一键起</td>
          <td>这页就是从容器里起的：app + postgres + redis 三个 healthy</td>
          <td><code class="inline">docker compose up -d --build</code> / <code class="inline">scripts/compose_smoke.sh</code></td>
        </tr>
        <tr>
          <td>CI 绿 + 测试</td>
          <td>不依赖网络的部分都在这页背后跑：127 个测试 / 93.66% 行覆盖</td>
          <td><code class="inline">bash scripts/check.sh</code>；GitHub Actions 两个 job</td>
        </tr>
        <tr>
          <td>指标 + 结构化日志 + 可追踪</td>
          <td>③ 页的指标卡与日志追踪卡：同一 request_id 能串起访问日志和用量日志</td>
          <td><code class="inline">curl --noproxy '*' localhost:8000/metrics</code></td>
        </tr>
        <tr>
          <td>降级与熔断</td>
          <td>③ 页的熔断卡实时显示每个 deployment 的 closed / half_open / open 与并发占用</td>
          <td><code class="inline">curl --noproxy '*' localhost:8000/admin/resilience</code></td>
        </tr>
        <tr>
          <td>可演示（流式 + 页面 + 日志截图）</td>
          <td>① 页流式打字机 + 本页 + <code class="inline">docs/screenshots/sse-demo.png</code></td>
          <td><code class="inline">bash scripts/smoke_w3.sh</code>（六步断言）</td>
        </tr>
      </tbody>
    </table>
    <p class="hint">
      熔断卡正常时全是 <span class="badge closed">closed</span>：只有连续 3 次上游失败才会变
      <span class="badge open">open</span> 并冷却 30 秒。想看它变红，把 <code class="inline">LLM_BASE_URL</code>
      指到一个会拒连的地址再连点几次，而不是在页面里造假。
      这里的测试数与覆盖率是写死的快照，以 README 顶部状态行为准。
    </p>
  </div>
</section>

<!-- ---------------------------------------------------------- 检索调试 -->
<section class="panel" id="panel-rag">
  <div class="grid">
    <div class="card">
      <h2>① 上传文档 <code class="inline">POST /v1/documents</code></h2>
      <label for="rag-file">文件（PDF / Word / PPT / 图片）</label>
      <input type="file" id="rag-file" accept=".pdf,.docx,.pptx,.png,.jpg,.jpeg,.webp,.bmp">
      <div class="row">
        <button class="primary" id="rag-upload">上传并入库</button>
        <button id="rag-clear-upload">清空结果</button>
      </div>
      <div class="status" id="rag-upload-status"></div>
      <pre class="out" id="rag-upload-result" style="min-height:60px"></pre>
      <p class="hint">
        首次上传返回 <code class="inline">201</code>，同一内容再传返回
        <code class="inline">200 + created=false</code>（内容哈希幂等）。
      </p>
    </div>
    <div class="card">
      <h2>② 检索 <code class="inline">GET /v1/search</code></h2>
      <label for="rag-query">查询（中文也可以）</label>
      <textarea id="rag-query" rows="2">检索增强生成怎么解决长尾知识</textarea>
      <div class="row">
        <label for="rag-topk" style="margin:0">Top-K</label>
        <input id="rag-topk" type="number" min="1" max="20" value="5" style="width:74px">
        <label for="rag-mode" style="margin:0">模式</label>
        <select id="rag-mode">
          <option value="hybrid">混合（向量 + BM25）</option>
          <option value="vector">纯向量</option>
          <option value="bm25">纯 BM25</option>
        </select>
        <button class="primary" id="rag-search">检索</button>
      </div>
      <div class="status" id="rag-search-status"></div>
      <div class="meta" id="rag-search-meta"></div>
      <p class="hint">
        检索质量取决于 <code class="inline">EMBEDDING_PROVIDER</code>：
        <code class="inline">hash</code> 只保证链路通（向量无语义），
        真实语义要配 <code class="inline">text-embedding-v3</code>。
      </p>
    </div>
  </div>
  <div id="rag-hits" style="margin-top:14px"></div>
  <p class="hint">
    溯源字段：文件名 / 页码 / 章节路径 / 块类型（<code class="inline">kind</code>：
    text / table / notes）/ <code class="inline">distance</code>（余弦距离，越小越像）与
    <code class="inline">score = 1 - distance</code>。表格块是整块入库的，点开能看到 Markdown 表格原文。
  </p>

  <div class="card" style="margin-top:16px">
    <h2>③ 问答 <code class="inline">POST /v1/ask</code>（W5：混合检索 → 精排 → 生成 + 强制引用 + 拒答）</h2>
    <label for="ask-question">问题（中文即可；留空会话就是单轮）</label>
    <textarea id="ask-question" rows="2">混合检索为什么用 RRF 而不是把两路分数加权相加？</textarea>
    <div class="row">
      <label for="ask-topk" style="margin:0">Top-K</label>
      <input id="ask-topk" type="number" min="1" max="20" value="5" style="width:74px">
      <label for="ask-mode" style="margin:0">模式</label>
      <select id="ask-mode">
        <option value="hybrid">混合（向量 + BM25）</option>
        <option value="vector">纯向量</option>
        <option value="bm25">纯 BM25</option>
      </select>
      <label for="ask-rerank" style="margin:0">
        <input id="ask-rerank" type="checkbox" checked style="width:auto"> 精排
      </label>
      <button class="primary" id="ask-run">提问</button>
      <button id="ask-new">新会话</button>
    </div>
    <div class="status" id="ask-status"></div>
    <div class="meta" id="ask-meta"></div>
    <pre class="out" id="ask-answer" style="min-height:90px;white-space:pre-wrap"></pre>
    <div id="ask-citations" style="margin-top:12px"></div>
    <p class="hint">
      引用由后端生成：模型只能在正文里写 <code class="inline">[n]</code>，编号越界会被单独列成「无效引用」，
      正文里一次都没被引用的片段列成「未被引用」——两者都不藏起来，因为它们是提示词与模型的真实表现。
      点引用卡上的「查看同页上下文」会把该片段原文再检索一次，落在第 ② 张卡的命中里。
      拒绝回答时不花生成费用（<code class="inline">tokens=0</code>），原因写在状态行。
    </p>
  </div>
</section>

<script>
  const $ = (sel) => document.querySelector(sel);
  const esc = (value) => String(value).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));

  let lastRequestId = "";

  // ---- 顶部健康检查：证明「进程活着」和「上游可用」是两件事
  async function checkHealth() {
    const el = $("#health");
    try {
      const res = await fetch("/healthz");
      const body = await res.json();
      el.innerHTML = '<span class="dot ok"></span><span>' +
        esc(body.service) + " · v" + esc(body.version) + "</span>";
    } catch (err) {
      el.innerHTML = '<span class="dot bad"></span><span>不可达</span>';
    }
  }

  // ---- tab 切换：离开状态页就停掉轮询，避免后台一直打 /admin/*
  let opsTimer = null;
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
      document.querySelectorAll(".panel").forEach((p) => {
        p.classList.toggle("active", p.id === "panel-" + tab.dataset.tab);
      });
      if (tab.dataset.tab === "ops") {
        refreshOps();
        if (!opsTimer) opsTimer = setInterval(refreshOps, 4000);
      } else if (opsTimer) {
        clearInterval(opsTimer);
        opsTimer = null;
      }
    });
  });

  // ---- ① 流式：首块之前的错误还能拿到真正的 HTTP 状态码
  async function sendStream() {
    const output = $("#chat-output");
    const status = $("#chat-status");
    const meta = $("#chat-meta");
    output.textContent = "";
    output.classList.remove("done");
    meta.textContent = "";
    status.textContent = "请求中…";
    const started = performance.now();
    try {
      const res = await fetch("/v1/chat/completions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          messages: [{ role: "user", content: $("#prompt").value }],
          stream: true,
        }),
      });
      if (!res.ok) {
        status.textContent = "HTTP " + res.status + "：" + (await res.text());
        return;
      }
      const requestId = res.headers.get("X-Request-ID") || "-";
      lastRequestId = requestId;
      status.textContent = "request_id=" + requestId;

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let firstChunkMs = 0;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if (!firstChunkMs) firstChunkMs = performance.now() - started;
        buffer += decoder.decode(value, { stream: true });
        // SSE 事件以空行分隔；最后一段可能不完整，留在 buffer 等下一块。
        const events = buffer.split("\n\n");
        buffer = events.pop() || "";
        for (const event of events) {
          if (!event.startsWith("data: ")) continue;
          const data = event.slice(6).trim();
          if (data === "[DONE]") continue;
          const payload = JSON.parse(data);
          if (payload.error) {
            status.textContent = "错误 " + payload.error.code + "：" + payload.error.message;
            continue;
          }
          const delta = payload.choices && payload.choices[0] && payload.choices[0].delta
            ? payload.choices[0].delta.content : null;
          if (delta) output.textContent += delta;
        }
      }
      output.classList.add("done");
      status.textContent = "完成 · request_id=" + lastRequestId;
      meta.innerHTML = "首块 <code>" + firstChunkMs.toFixed(0) + "ms</code> · " +
        "总耗时 <code>" + (performance.now() - started).toFixed(0) + "ms</code> · " +
        "流式不计 token/成本（W3 已知限制）";
    } catch (err) {
      status.textContent = "请求失败：" + err;
    }
  }

  // ---- ① 非流式：能拿到 usage 与 cost，正好对照流式的差异
  async function sendOnce() {
    const output = $("#chat-output");
    const status = $("#chat-status");
    const meta = $("#chat-meta");
    output.classList.remove("done");
    output.textContent = "";
    status.textContent = "请求中…";
    const started = performance.now();
    try {
      const res = await fetch("/v1/chat/completions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          messages: [{ role: "user", content: $("#prompt").value }],
          stream: false,
        }),
      });
      const body = await res.json();
      if (!res.ok) {
        status.textContent = "HTTP " + res.status + "：" + JSON.stringify(body);
        return;
      }
      lastRequestId = body.id || "-";
      output.textContent = body.choices[0].message.content;
      output.classList.add("done");
      status.textContent = "完成 · request_id=" + lastRequestId;
      const usage = body.usage;
      meta.innerHTML = "model <code>" + esc(body.model) + "</code> · " +
        "tokens <code>" + usage.prompt_tokens + " + " + usage.completion_tokens +
        " = " + usage.total_tokens + "</code> · " +
        "cost <code>$" + usage.cost_usd.toExponential(3) + "</code> · " +
        "耗时 <code>" + (performance.now() - started).toFixed(0) + "ms</code>";
    } catch (err) {
      status.textContent = "请求失败：" + err;
    }
  }

  // ---- ② 抽取：schema 里故意能改错，用来演示四层防线
  async function runExtract(withBadData) {
    const status = $("#extract-status");
    const output = $("#extract-output");
    let schema;
    try {
      schema = JSON.parse($("#extract-schema").value);
    } catch (err) {
      status.textContent = "JSON Schema 不是合法 JSON：" + err;
      return;
    }
    const text = withBadData
      ? "这个人没有留下姓名，也没有说年龄，只说了一句「改天聊」。"
      : $("#extract-text").value;
    status.textContent = "请求中…";
    output.textContent = "";
    const started = performance.now();
    try {
      const res = await fetch("/v1/extract", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: text, schema: schema }),
      });
      const body = await res.json();
      if (!res.ok) {
        status.textContent = "HTTP " + res.status + " · " + (body.error ? body.error.code : "？");
        output.textContent = JSON.stringify(body, null, 2);
        return;
      }
      lastRequestId = body.id || "-";
      output.textContent = JSON.stringify(body.data, null, 2);
      status.textContent = "完成 · request_id=" + lastRequestId +
        " · " + (performance.now() - started).toFixed(0) + "ms";
    } catch (err) {
      status.textContent = "请求失败：" + err;
    }
  }

  // ---- ③ 指标：手写解析 Prometheus 文本格式（不引第三方库）
  function parseMetrics(text) {
    const counters = new Map();
    const gauges = new Map();
    const hist = new Map(); // key=标签串 -> {labels, buckets, sum, count}
    const lines = text.split("\n");
    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed || trimmed.startsWith("#")) continue;
      const m = trimmed.match(/^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{([^}]*)\})?\s+(-?[0-9.eE+]+)$/);
      if (!m) continue;
      const name = m[1];
      const labelText = m[3] || "";
      const value = Number(m[4]);
      const labels = {};
      if (labelText) {
        for (const part of labelText.split(",")) {
          const kv = part.match(/^([a-zA-Z_][a-zA-Z0-9_]*)="(.*)"$/);
          if (kv) labels[kv[1]] = kv[2];
        }
      }
      const histMatch = name.match(/^(.*)_(bucket|sum|count)$/);
      if (histMatch && histMatch[1].startsWith("llm_gateway_request_duration_seconds")) {
        const base = histMatch[1];
        const suffix = histMatch[2];
        const le = labels.le;
        delete labels.le;
        const key = base + JSON.stringify(Object.entries(labels).sort());
        let entry = hist.get(key);
        if (!entry) {
          entry = { labels: labels, buckets: [], sum: 0, count: 0 };
          hist.set(key, entry);
        }
        if (suffix === "bucket") entry.buckets.push({ le: le === "+Inf" ? Infinity : Number(le), cum: value });
        else if (suffix === "sum") entry.sum = value;
        else entry.count = value;
        continue;
      }
      const target = name.endsWith("_total") ? counters : gauges;
      if (!target.has(name)) target.set(name, []);
      target.get(name).push({ labels: labels, value: value });
    }
    return { counters: counters, gauges: gauges, hist: hist };
  }

  // 本页自己的轮询请求要过滤掉，否则会看见 /admin/* 一直涨
  function isSelfPollution(labels) {
    const path = labels.path || "";
    return path.startsWith("/admin") || path === "/metrics" || path === "/";
  }

  function formatSeconds(value) {
    return value >= 1 ? value.toFixed(2) + "s" : (value * 1000).toFixed(0) + "ms";
  }

  function renderMetrics(text) {
    const parsed = parseMetrics(text);
    const rows = [];
    const requests = parsed.counters.get("llm_gateway_requests_total") || [];
    for (const item of requests) {
      if (isSelfPollution(item.labels)) continue;
      rows.push(item);
    }
    rows.sort((a, b) => b.value - a.value);
    let html = "";
    if (rows.length) {
      html += "<table><thead><tr><th>请求</th><th class='num'>次数</th></tr></thead><tbody>";
      for (const item of rows.slice(0, 8)) {
        const l = item.labels;
        html += "<tr><td>" + esc(l.method || "?") + " " + esc(l.path || "?") +
          " <span class='badge closed'>" + esc(l.status || "?") + "</span></td><td class='num'>" +
          item.value + "</td></tr>";
      }
      html += "</tbody></table>";
    } else {
      html += "<div class='empty'>还没有被统计的业务请求</div>";
    }

    const latency = [];
    for (const [key, entry] of parsed.hist) {
      if (isSelfPollution(entry.labels)) continue;
      if (!entry.count) continue;
      latency.push(entry);
    }
    if (latency.length) {
      html += "<table style='margin-top:10px'><thead><tr><th>延迟</th>" +
        "<th class='num'>n</th><th class='num'>avg</th><th class='num'>p95 ≤</th></tr></thead><tbody>";
      for (const entry of latency.slice(0, 5)) {
        const avg = entry.sum / entry.count;
        const target = entry.count * 0.95;
        let p95 = Infinity;
        for (const bucket of entry.buckets.slice().sort((a, b) => a.le - b.le)) {
          if (bucket.cum >= target) { p95 = bucket.le; break; }
        }
        html += "<tr><td>" + esc(entry.labels.path || "?") + "</td><td class='num'>" +
          entry.count + "</td><td class='num'>" + formatSeconds(avg) + "</td><td class='num'>" +
          (p95 === Infinity ? "—" : formatSeconds(p95)) + "</td></tr>";
      }
      html += "</tbody></table>";
    }

    const inFlight = parsed.gauges.get("llm_gateway_in_flight_requests") || [];
    const current = inFlight.length ? inFlight[0].value : 0;
    html += "<div class='kv' style='margin-top:10px'><span>in_flight（此刻在处理的请求）</span><span>" +
      current + "</span></div>";
    const total = rows.reduce((acc, item) => acc + item.value, 0);
    html += "<div class='kv'><span>业务请求总数（不含本页轮询）</span><span>" + total + "</span></div>";
    html += "<p class='hint'>in_flight 是进程级 gauge，包含本页刷新自己发出的 3 个请求。</p>";
    $("#metrics-body").innerHTML = html;
  }

  // ---- ③ 账本：累计 token / 成本 + 最近明细
  function renderUsage(data) {
    let html = "";
    html += "<div class='kv'><span>请求数</span><span>" + data.requests + "</span></div>";
    html += "<div class='kv'><span>prompt / completion</span><span>" +
      data.prompt_tokens + " / " + data.completion_tokens + "</span></div>";
    html += "<div class='kv'><span>累计成本</span><span>$" + data.cost_usd.toExponential(3) + "</span></div>";

    const models = Object.entries(data.by_model || {});
    if (models.length) {
      html += "<table style='margin-top:10px'><thead><tr><th>model</th><th class='num'>次</th>" +
        "<th class='num'>tokens</th><th class='num'>成本</th></tr></thead><tbody>";
      for (const [model, bucket] of models) {
        html += "<tr><td>" + esc(model) + "</td><td class='num'>" + bucket.requests +
          "</td><td class='num'>" + (bucket.prompt_tokens + bucket.completion_tokens) +
          "</td><td class='num'>$" + Number(bucket.cost_usd).toExponential(2) + "</td></tr>";
      }
      html += "</tbody></table>";
    }

    const recent = (data.recent || []).slice(-5).reverse();
    if (recent.length) {
      html += "<table style='margin-top:10px'><thead><tr><th>request_id</th><th>route</th>" +
        "<th class='num'>tokens</th><th class='num'>延迟</th></tr></thead><tbody>";
      for (const item of recent) {
        html += "<tr><td><code class='inline'>" + esc(item.request_id || "-") + "</code></td><td>" +
          esc(item.route) + "</td><td class='num'>" + item.total_tokens +
          "</td><td class='num'>" + item.latency_ms + "ms</td></tr>";
      }
      html += "</tbody></table>";
    } else {
      html += "<div class='empty'>还没有成功调用（先在上面发一次非流式对话）</div>";
    }
    $("#usage-body").innerHTML = html;
  }

  // ---- ③ 韧性：熔断器状态 + 并发占用 + 超时配置
  function renderResilience(data) {
    let html = "";
    const breakers = Object.entries(data.circuit_breakers || {});
    if (breakers.length) {
      html += "<table><thead><tr><th>deployment</th><th>状态</th></tr></thead><tbody>";
      for (const [key, state] of breakers) {
        html += "<tr><td>" + esc(key) + "</td><td><span class='badge " + esc(state) + "'>" +
          esc(state) + "</span></td></tr>";
      }
      html += "</tbody></table>";
    } else {
      html += "<div class='empty'>还没有失败记录：成功调用不会往熔断器里写 key</div>";
    }
    const concurrency = data.concurrency || {};
    html += "<div class='kv' style='margin-top:10px'><span>并发占用 / 上限</span><span>" +
      concurrency.in_flight + " / " + concurrency.max_concurrency + "</span></div>";
    html += "<div class='kv'><span>排队超时</span><span>" + concurrency.queue_timeout_s + "s</span></div>";
    const timeouts = data.timeouts || {};
    html += "<div class='kv'><span>connect / read 超时</span><span>" +
      timeouts.connect_s + "s / " + timeouts.read_s + "s</span></div>";
    $("#res-body").innerHTML = html;
  }

  // ---- ③ 日志追踪：同一 request_id 串起两条结构化日志
  function renderTrace() {
    const el = $("#trace-body");
    if (!lastRequestId) {
      el.innerHTML = "<div class='empty'>先在 ①② 页发一次请求，这里会给出对应 request_id 的排查命令</div>";
      return;
    }
    const cmd = "docker compose logs app | grep " + lastRequestId;
    el.innerHTML =
      "<div class='kv'><span>最近一次 request_id</span><span><code class='inline'>" +
      esc(lastRequestId) + "</code></span></div>" +
      "<label>按 request_id 串起访问日志与用量日志</label>" +
      "<pre class='out' style='min-height:0;margin-top:4px'>" + esc(cmd) + "</pre>" +
      "<div class='row'><button id='copy-log'>复制命令</button></div>" +
      "<p class='hint'>日志里 <code class='inline'>event=http_access</code> 有 method/path/status/latency，" +
      "<code class='inline'>event=llm_usage</code> 有 model/tokens/cost，两者共用同一个 request_id。</p>";
    const btn = $("#copy-log");
    if (btn) {
      btn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(cmd);
          btn.textContent = "已复制";
        } catch (err) {
          btn.textContent = "复制失败，请手动选中";
        }
      });
    }
  }

  async function refreshOps() {
    const status = $("#ops-status");
    try {
      const [metricsRes, usageRes, resRes] = await Promise.all([
        fetch("/metrics"),
        fetch("/admin/usage"),
        fetch("/admin/resilience"),
      ]);
      renderMetrics(await metricsRes.text());
      renderUsage(await usageRes.json());
      renderResilience(await resRes.json());
      renderTrace();
      status.textContent = "已刷新 " + new Date().toLocaleTimeString();
    } catch (err) {
      status.textContent = "刷新失败：" + err;
    }
  }

  $("#send-stream").addEventListener("click", sendStream);
  $("#send-once").addEventListener("click", sendOnce);
  $("#extract-run").addEventListener("click", () => runExtract(false));
  $("#extract-bad").addEventListener("click", () => runExtract(true));
  // ---- ⑤ 检索调试：上传 → 入库 → 检索，命中带溯源
  function renderUploadResult(body) {
    const rows = [
      ["document_id", body.document_id],
      ["filename", body.filename],
      ["doc_type", body.doc_type],
      ["page_count", body.page_count],
      ["chunk_count", body.chunk_count],
      ["status", body.status],
      ["created", String(body.created)],
      ["embedded / reused", body.embedded_count + " / " + body.reused_count],
      ["took_ms", body.took_ms],
    ];
    return rows.map(([key, value]) => key + ": " + value).join("\n");
  }

  async function uploadDocument() {
    const status = $("#rag-upload-status");
    const out = $("#rag-upload-result");
    const input = $("#rag-file");
    const file = input.files && input.files[0];
    if (!file) {
      status.textContent = "先选一个文件";
      return;
    }
    const form = new FormData();
    form.append("file", file);
    const started = performance.now();
    status.textContent = "上传并入库中…（大文件要等整份处理完）";
    out.textContent = "";
    try {
      const res = await fetch("/v1/documents", { method: "POST", body: form });
      const body = await res.json();
      const ms = Math.round(performance.now() - started);
      if (!res.ok) {
        const err = body && body.error ? body.error : body;
        status.textContent = "失败 " + res.status + " · " + (err.code || "error") + " · " + (err.message || "");
        out.textContent = JSON.stringify(body, null, 2);
        return;
      }
      status.textContent = (body.created ? "首次入库 201" : "已存在，跳过 200") + " · " + ms + "ms";
      out.textContent = renderUploadResult(body);
    } catch (err) {
      status.textContent = "请求失败：" + err;
    }
  }

  // 高亮只做字面量子串：按 indexOf 切段，逐段 esc 之后再拼 <mark>。
  // 反过来（先 esc 整段再拼标签）会把用户输入里的 <mark> 之类原样渲染，等于给自己开 XSS。
  function highlightHit(text, query) {
    const needle = String(query || "").trim();
    const source = String(text || "");
    if (!needle) return esc(source);
    const haystack = source.toLowerCase();
    const lowered = needle.toLowerCase();
    let html = "";
    let from = 0;
    let at = haystack.indexOf(lowered);
    while (at !== -1) {
      html += esc(source.slice(from, at)) + "<mark>" + esc(source.slice(at, at + needle.length)) + "</mark>";
      from = at + needle.length;
      at = haystack.indexOf(lowered, from);
    }
    return html + esc(source.slice(from));
  }

  function renderHits(body, query) {
    const box = $("#rag-hits");
    const hits = body.hits || [];
    if (!hits.length) {
      box.innerHTML = "<div class='empty'>没有命中：库里可能还没有向量（先上传一份文档）</div>";
      return;
    }
    let html = "";
    hits.forEach((hit, index) => {
      const where = [hit.filename, "第 " + hit.page + " 页", hit.section || "（无章节）"].join(" · ");
      html += "<div class='hit'>" +
        "<div class='hit-head'><span class='rank'>#" + (index + 1) + "</span>" +
        "<span>" + esc(where) + "</span>" +
        "<span class='tag'>" + esc(hit.kind) + "</span>" +
        "<span class='score'>score " + Number(hit.score).toFixed(3) +
        " · distance " + (hit.distance == null ? "—" : Number(hit.distance).toFixed(4)) +
        " · " + esc(hit.matched_by || "vector") +
        (hit.rerank_score == null ? "" : " · rerank " + Number(hit.rerank_score).toFixed(3)) +
        "</span></div>" +
        "<div class='hit-text'>" + highlightHit(hit.content, query) + "</div>" +
        "<div class='hit-head' style='margin-top:8px'><span>chunk_id " + hit.chunk_id +
        "</span><span>document_id " + esc(hit.document_id) + "</span></div>" +
        "</div>";
    });
    box.innerHTML = html;
  }

  async function searchChunks() {
    const status = $("#rag-search-status");
    const meta = $("#rag-search-meta");
    const query = $("#rag-query").value.trim();
    const topK = Number($("#rag-topk").value || 5);
    if (!query) {
      status.textContent = "查询不能为空";
      return;
    }
    const mode = $("#rag-mode").value || "hybrid";
    const params = new URLSearchParams({ q: query, top_k: String(topK), mode });
    const started = performance.now();
    status.textContent = "检索中…";
    meta.textContent = "";
    try {
      const res = await fetch("/v1/search?" + params.toString());
      const body = await res.json();
      const ms = Math.round(performance.now() - started);
      if (!res.ok) {
        const err = body && body.error ? body.error : body;
        status.textContent = "失败 " + res.status + " · " + (err.code || "error") + " · " + (err.message || "");
        return;
      }
      renderHits(body, query);
      status.textContent = "命中 " + body.hits.length + " 条 · 端到端 " + ms + "ms";
      meta.textContent = "mode=" + body.mode + " · model=" + body.model +
        " · provider=" + body.provider + " · dim=" + body.dim +
        " · server " + body.took_ms + "ms" +
        " · rerank " + (body.rerank == null ? "—" :
          (body.rerank.applied
            ? "on " + body.rerank.took_ms + "ms/" + body.rerank.tokens + "tok · 重合 " +
              Math.round(body.rerank.overlap * 100) + "%"
            : "off（" + body.rerank.reason + "）"));
    } catch (err) {
      status.textContent = "请求失败：" + err;
    }
  }

  $("#refresh-ops").addEventListener("click", refreshOps);
  $("#rag-upload").addEventListener("click", uploadDocument);
  $("#rag-search").addEventListener("click", searchChunks);
  $("#rag-query").addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") searchChunks();
  });
  $("#rag-clear-upload").addEventListener("click", () => {
    $("#rag-upload-result").textContent = "";
    $("#rag-upload-status").textContent = "";
    $("#rag-hits").innerHTML = "";
    $("#rag-search-status").textContent = "";
    $("#rag-search-meta").textContent = "";
  });
  // ---- ⑥ 问答（W5-D4/D5）：答案 + 强制引用 + 拒答 + 多轮
  let askSessionId = "";
  function renderAsk(body) {
    const answer = $("#ask-answer");
    const cites = $("#ask-citations");
    if (body.abstained) {
      answer.textContent = "（拒答）" + (body.answer || "") + "\n原因：" + (body.reason || "—");
    } else {
      answer.textContent = body.answer || "";
    }
    const list = body.citations || [];
    if (!list.length) {
      cites.innerHTML = "<div class='empty'>没有引用（拒答时正常：没有依据就不给答案）</div>";
    } else {
      cites.innerHTML = list.map((cite) => {
        const where = [cite.filename, "第 " + cite.page + " 页", cite.section || "（无章节）"].join(" · ");
        return "<div class='hit'>" +
          "<div class='hit-head'><span class='rank'>[" + cite.index + "]</span>" +
          "<span>" + esc(where) + "</span>" +
          "<span class='tag'>" + esc(cite.doc_type) + "</span>" +
          "<span class='score'>distance " +
          (cite.distance == null ? "—" : Number(cite.distance).toFixed(4)) +
          " · chunk_id " + cite.chunk_id + "</span></div>" +
          "<div class='hit-text'>" + esc(cite.quote || "") + "</div>" +
          "<div class='row' style='margin-top:6px'>" +
          "<button class='ask-jump' data-quote='" + esc(cite.quote || "") + "'>查看同页上下文</button>" +
          "</div></div>";
      }).join("");
      cites.querySelectorAll(".ask-jump").forEach((button) => {
        button.addEventListener("click", () => {
          $("#rag-query").value = button.dataset.quote || "";
          searchChunks();
          document.getElementById("panel-rag").scrollIntoView({ behavior: "smooth", block: "start" });
        });
      });
    }
    const bad = body.invalid_citations || [];
    const unused = body.uncited || false;
    let tail = "";
    if (bad.length) tail += " · 无效引用 [" + bad.join(", ") + "]";
    if (unused) tail += " · 有片段未被引用";
    $("#ask-status").textContent =
      (body.abstained ? "拒答" : "作答") + " · 端到端 " + Math.round(performance.now() - askStartedAt) + "ms" + tail;
    const rerank = body.rerank == null ? "—" :
      (body.rerank.applied
        ? "on " + body.rerank.took_ms + "ms/" + body.rerank.tokens + "tok"
        : "off（" + body.rerank.reason + "）");
    $("#ask-meta").textContent =
      "mode=" + body.mode + " · model=" + body.model + " · provider=" + body.provider +
      " · tokens " + (body.usage ? body.usage.total_tokens : 0) +
      " · server " + body.took_ms + "ms · rerank " + rerank +
      " · 会话 " + (body.session_id || "（未落库）") +
      " · 轮次 " + (body.turn_index == null ? "—" : body.turn_index) +
      (body.rewritten_question && body.rewritten_question !== body.question
        ? " · 改写：" + body.rewritten_question
        : "") +
      (body.intent && body.intent !== "knowledge" ? " · 意图 " + body.intent : "");
  }

  let askStartedAt = 0;
  async function askQuestion() {
    const status = $("#ask-status");
    const question = $("#ask-question").value.trim();
    if (!question) {
      status.textContent = "问题不能为空";
      return;
    }
    const topK = Number($("#ask-topk").value || 5);
    const mode = $("#ask-mode").value || "hybrid";
    const rerank = $("#ask-rerank").checked;
    status.textContent = "检索并生成中…（要等模型把一段话写完）";
    $("#ask-meta").textContent = "";
    $("#ask-answer").textContent = "";
    $("#ask-citations").innerHTML = "";
    askStartedAt = performance.now();
    try {
      const res = await fetch("/v1/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question: question,
          top_k: topK,
          mode: mode,
          rerank: rerank,
          session_id: askSessionId || null,
        }),
      });
      const body = await res.json();
      if (!res.ok) {
        const err = body && body.error ? body.error : body;
        status.textContent = "失败 " + res.status + " · " + (err.code || "error") + " · " + (err.message || "");
        return;
      }
      askSessionId = body.session_id || askSessionId;
      renderAsk(body);
    } catch (err) {
      status.textContent = "请求失败：" + err;
    }
  }

  $("#ask-run").addEventListener("click", askQuestion);
  $("#ask-question").addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") askQuestion();
  });
  $("#ask-new").addEventListener("click", () => {
    askSessionId = "";
    $("#ask-answer").textContent = "";
    $("#ask-citations").innerHTML = "";
    $("#ask-meta").textContent = "";
    $("#ask-status").textContent = "已开新会话（下次提问不带历史）";
  });
  checkHealth();
</script>
</body>
</html>
"""

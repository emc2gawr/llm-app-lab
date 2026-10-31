"""W2-D5：一个不依赖前端工具链的 SSE 打字机页面。

页面只做三件事：
1. 输入一句话，调用 `POST /v1/chat/completions`，`stream=true`；
2. 用 `ReadableStream` 逐块读取 SSE，把 `delta.content` 追加到页面；
3. 处理 HTTP 错误、SSE error 帧和 `[DONE]`，让演示过程可解释。
"""

INDEX_HTML: str = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>llm-app-lab · SSE 打字机</title>
  <!-- 内联 favicon：省一个静态文件，也避免浏览器每次打 /favicon.ico 报 404。 -->
  <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Crect width='16' height='16' rx='3' fill='%23111'/%3E%3C/svg%3E">
  <style>
    body { max-width: 760px; margin: 48px auto; padding: 0 20px; font-family: system-ui, sans-serif; color: #222; }
    h1 { font-size: 24px; }
    textarea { width: 100%; height: 80px; box-sizing: border-box; padding: 10px; font: inherit; }
    button { margin-top: 10px; padding: 8px 18px; font: inherit; cursor: pointer; }
    #status { color: #777; font-size: 13px; min-height: 20px; }
    #output { white-space: pre-wrap; background: #f6f8fa; padding: 16px; min-height: 120px; border-radius: 6px; }
    #output::after { content: "▍"; animation: blink 1s step-start infinite; }
    #output.done::after { content: ""; }
    @keyframes blink { 50% { opacity: 0; } }
  </style>
</head>
<body>
  <h1>llm-app-lab · SSE 打字机</h1>
  <textarea id="prompt">用一句话介绍你自己</textarea>
  <button id="send">发送（流式）</button>
  <div id="status"></div>
  <pre id="output"></pre>

  <script>
    const promptEl = document.querySelector("#prompt");
    const sendEl = document.querySelector("#send");
    const statusEl = document.querySelector("#status");
    const outputEl = document.querySelector("#output");

    async function send() {
      outputEl.textContent = "";
      outputEl.classList.remove("done");
      statusEl.textContent = "请求中…";
      sendEl.disabled = true;

      try {
        const response = await fetch("/v1/chat/completions", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            messages: [{ role: "user", content: promptEl.value }],
            stream: true,
          }),
        });

        // 第一块之前失败：服务端还能返回真正的 HTTP 状态码和统一错误体。
        if (!response.ok) {
          statusEl.textContent = `HTTP ${response.status}: ${await response.text()}`;
          return;
        }

        statusEl.textContent = `request_id=${response.headers.get("X-Request-ID") || "-"}`;
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";

        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });

          // SSE 事件以空行分隔；最后一段可能不完整，留在 buffer 等下一块。
          const events = buffer.split("\\n\\n");
          buffer = events.pop() || "";
          for (const event of events) {
            if (!event.startsWith("data: ")) continue;
            const data = event.slice(6).trim();
            if (data === "[DONE]") continue;
            const payload = JSON.parse(data);
            if (payload.error) {
              statusEl.textContent = `错误 ${payload.error.code}: ${payload.error.message}`;
              continue;
            }
            const delta = payload.choices?.[0]?.delta?.content;
            if (delta) outputEl.textContent += delta;
          }
        }

        outputEl.classList.add("done");
        statusEl.textContent = "完成";
      } catch (error) {
        statusEl.textContent = `请求失败: ${error}`;
      } finally {
        sendEl.disabled = false;
      }
    }

    sendEl.addEventListener("click", send);
  </script>
</body>
</html>
"""

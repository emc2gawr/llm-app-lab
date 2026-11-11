"""W7：手写 Agent 循环（Function Calling，不引任何 Agent 框架）。

三个模块，职责单一：

- `lab.agent.tools`：工具注册表 + 内置工具。工具永不抛异常，失败也是
  `ToolResult`；schema 从函数签名自动生成。
- `lab.agent.loop`：状态机（决策轮 → 执行工具 → 回填 → 再决策），三道护栏
  （max_steps / 重复调用 / token 预算），以异步生成器吐 `AgentEvent`。
- `lab.api.agent_routes`：把事件流翻译成 SSE 帧，复用 W3–W6 的账本与熔断。

为什么不用 LangChain / AutoGen：本仓库已有的 `LLMClient` 组合了熔断、重试、
并发闸门、成本记账四件事，框架会旁路它们；而 W7 要交付的正是「循环怎么控制」
这件事本身，套框架就把它藏起来了。

分段提交方便对照课程 D1–D4：

- W7-M1（`feat(provider)`）：协议层 —— `tools` 能进、`tool_calls` 能出。
- W7-M2（`feat(agent)`）：工具层 —— 注册表 5 个内置工具，工具永不抛异常。
- W7-M3（`feat(agent)`）：循环层 —— 状态机 + 三道护栏 + 事件流。
"""

from __future__ import annotations

__all__: list[str] = []

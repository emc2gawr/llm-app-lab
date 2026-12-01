"""手写 Agent 循环（Function Calling，不引 Agent 框架）。
分层：`lab.agent.tools` → `lab.agent.loop`（状态机+护栏）→ `lab.api.agent_routes` SSE；`__all__` 为空，子模块需显式导入。
"""

from __future__ import annotations

__all__: list[str] = []

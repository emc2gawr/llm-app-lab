"""RAG 数据侧。

W4 的链路是：**文档 → 解析 → 清洗 → 切片 → 向量化 → 入库 → 检索**。
这个包只放"数据侧"的纯逻辑，不碰 HTTP 层（接口在 `lab.api`，M7 才接）。

当前（D2）只有 `parsing/`：把各种格式变成统一的 `ParsedDocument`。
后续按模块往里长：D3 清洗、D4 切片、D5 向量化。
"""

from __future__ import annotations

__all__: list[str] = []

"""W8-F2：`manager.diagnostics()` 不能留着上一次的结论。

这一族 bug 的共同点：**接口一切正常**，只有界面上那行字是错的。前一个是
「reload 不重读配置」（新服务器永远连不上），这个是「诊断不清空」（服务器
已经停用了，旁边还写着「已连接 · 16 个工具」）。

两个具体场景：

1. 把最后一台服务器停用 → `start()` 走到 `if not self.configs: return` 提前
   返回，`self._diagnostics` 保持上一次的值。界面上同一行同时显示「已停用」
   和「已连接」，用户没法判断配置到底生效了没有 —— 而这一页唯一的用途就是
   回答这个问题。
2. 调 `stop()` 之后问诊断 → `stop()` 只清了连接和工具列表，没清诊断。
   `lab doctor` 的 MCP 检查就是 `start()` → 读诊断 → `stop()`，读到的必须是
   本次探测的结果。
"""

from __future__ import annotations

import pytest

from lab.mcp import manager as mg
from lab.mcp.config import McpServerConfig


def _config(server_id: str) -> McpServerConfig:
    return McpServerConfig(
        id=server_id,
        label=f"服务器 {server_id}",
        transport="stdio",
        command="npx",
        args=["-y", "some-server"],
    )


class _Stub:
    def __init__(self, server_id: str) -> None:
        self.server_id = server_id
        self.label = f"服务器 {server_id}"
        self.close_count = 0

    async def list_tools(self) -> list[object]:
        return []

    async def close(self) -> None:
        self.close_count += 1


@pytest.fixture(autouse=True)
def _stub_open(monkeypatch: pytest.MonkeyPatch) -> None:
    async def factory(config: McpServerConfig, *, connect_timeout_s: float) -> _Stub:
        return _Stub(config.id)

    monkeypatch.setattr(mg, "open_connection", factory)


async def test_disabling_every_server_clears_the_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """停用最后一台之后，诊断里不能再留着它「已连接」。"""
    disk: list[McpServerConfig] = [_config("only")]
    monkeypatch.setattr(mg, "enabled_servers", lambda: list(disk))

    manager = mg.build_manager()
    await manager.start()
    assert [item.server_id for item in manager.diagnostics()] == ["only"]

    # 界面上把它停用：配置文件里空台，然后 reload
    disk.clear()
    await manager.reload()

    assert manager.diagnostics() == [], (
        "停用最后一台之后诊断没有清空：界面上会同时显示「已停用」和「已连接」，"
        "用户无法判断配置是否生效"
    )
    assert manager.tool_specs() == []


async def test_stop_clears_the_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    """`stop()` 之后不能还能读到「上次连着」的诊断。

    `lab doctor` 的 MCP 检查是 start → 读诊断 → stop。如果 stop 不清，
    下一次探测读到的可能是上一次的结论（尤其全挂的时候，会看起来像连上了）。
    """
    monkeypatch.setattr(mg, "enabled_servers", lambda: [_config("only")])

    manager = mg.build_manager()
    await manager.start()
    assert manager.diagnostics()

    await manager.stop()

    assert manager.diagnostics() == [], "stop() 之后诊断必须是空的"


async def test_restarting_after_stop_rebuilds_the_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """清空不能变成「再也写不进去」：再 start 一次要重新有诊断。"""
    monkeypatch.setattr(mg, "enabled_servers", lambda: [_config("only")])

    manager = mg.build_manager()
    await manager.start()
    await manager.stop()
    await manager.start()

    assert [item.server_id for item in manager.diagnostics()] == ["only"]
    assert [spec.name for spec in manager.tool_specs()] == []

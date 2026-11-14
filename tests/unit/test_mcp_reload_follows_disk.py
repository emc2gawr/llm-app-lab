"""W8-F2：`reload()` 必须重新读配置，否则界面上新增的服务器永远连不上。

这个 bug 的症状特别容易漏：`reload()` 自己「断开→重连」完全正常，接口也
返回 `reload_error: null`，只有「新加的那台是不是连上了」这一件事不对。所以
这里的断言刻意不看「有没有报错」，只看「新配置里的服务器有没有被打开」。

`pyproject.toml` 里 `asyncio_mode = "auto"`，所以异步测试不用加装饰器。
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
    """够用的连接替身：`_start_one` 只调 `list_tools`，`stop` 只调 `close`。"""

    def __init__(self, server_id: str) -> None:
        self.server_id = server_id
        self.label = f"服务器 {server_id}"
        self.close_count = 0

    async def list_tools(self) -> list[object]:
        return []

    async def close(self) -> None:
        self.close_count += 1


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """记录每次真正被打开的是哪台服务器（按打开顺序）。"""
    record: list[str] = []

    async def factory(config: McpServerConfig, *, connect_timeout_s: float) -> _Stub:
        record.append(config.id)
        return _Stub(config.id)

    monkeypatch.setattr(mg, "open_connection", factory)
    return record


async def test_reload_rereads_the_config_file(
    monkeypatch: pytest.MonkeyPatch, opened: list[str]
) -> None:
    """跟着磁盘走的管理器：`reload()` 要重新读文件，新加的那台才会连上。

    没有这条守卫时 `reload()` = `stop()` + `start()`，而 `start()` 用的是
    构造时那份 `self.configs` —— 新服务器永远进不来，而接口一切正常。
    """
    disk: list[McpServerConfig] = [_config("old")]
    monkeypatch.setattr(mg, "enabled_servers", lambda: list(disk))

    manager = mg.build_manager()
    assert manager.follow_disk is True

    await manager.start()
    assert opened == ["old"]

    # 界面上新增一台，然后 reload（接口在写操作之后就是这么做的）
    disk.append(_config("new"))
    await manager.reload()

    assert "new" in opened, (
        "reload() 没有重新读配置：新加的服务器没有被打开，"
        "而线上接口会返回 reload_error: null（看起来像成功了）"
    )


async def test_reload_keeps_pinned_configs(
    monkeypatch: pytest.MonkeyPatch, opened: list[str]
) -> None:
    """显式 pin 了配置的管理器：`reload()` 不去读文件。

    这条守住「别为了修上面那条，把显式传入的配置也换掉」—— 测试、以及
    将来可能的「临时只连这几台」都依赖这份确定性。
    """
    monkeypatch.setattr(mg, "enabled_servers", lambda: [_config("from-disk")])

    manager = mg.build_manager([_config("pinned")])
    assert manager.follow_disk is False

    await manager.start()
    await manager.reload()

    assert [config.id for config in manager.configs] == ["pinned"]
    assert opened == ["pinned", "pinned"]
    assert "from-disk" not in opened

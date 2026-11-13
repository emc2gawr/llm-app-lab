"""W8-B1-4：MCP 与应用的两处接线。

`manager.py` 自己测得再透，接不上就等于没做。这里守的是两个"接不上也不报错"的位置：

1. `main.py` 的 lifespan —— 少了它，MCP 服务器要么永远不连，要么连上之后没人收尸
   （node 子进程留到用户重启电脑）。而这个函数在正常路径上**没有返回值**，
   漏掉 `yield` 唯一的症状是"应用启动即退出"，很难从日志看出根因。
2. `tools.py` 的 `mcp_tools` 参数 —— 少了它，注册表里一个 MCP 工具都没有，
   模型会说"我没有搜索工具"，而日志一片安静。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lab.agent.tools import ToolRegistry, ToolResult, build_default_registry
from lab.api.main import create_app
from lab.mcp import manager as mgr


async def _echo_handler() -> ToolResult:
    """无参 handler。

    不能写成 `**_`：`_bind_arguments` 用 `inspect.signature` 列出的是
    `['_']`，于是"一个参数都不传"会被判成缺了必需参数 `_`。真实的 MCP
    handler 是 `async def call(**arguments)` 但 `build_spec` 会替它挂上
    `__signature__`，这里的手写 spec 没有那一层，所以直接写成无参。
    """
    return ToolResult(content="来自 MCP 的结果")


def _spec(name: str = "mcp__exa__search") -> mgr.ToolSpec:
    return mgr.ToolSpec(
        name=name,
        description="搜网页",
        parameters={"type": "object", "properties": {}},
        kind="read",
        handler=_echo_handler,
        timeout_s=45.0,
    )


# --------------------------------------------------- 1. 注册表接上 MCP 工具


def test_mcp_tools_are_registered() -> None:
    registry = build_default_registry(mcp_tools=[_spec()])

    assert "mcp__exa__search" in registry.names()
    assert registry.get("mcp__exa__search").timeout_s == 45.0


async def test_registered_mcp_tool_is_invocable() -> None:
    """`specs()` 里会出现、`invoke()` 也能跑，才算真的接上了。"""
    registry = build_default_registry(mcp_tools=[_spec()])

    result = await registry.invoke("mcp__exa__search", "{}")

    assert result.ok is True
    assert result.content == "来自 MCP 的结果"


def test_openai_payload_contains_the_mcp_tool() -> None:
    """漏了这一步，模型根本不知道有这个工具（请求体里没有它）。"""
    registry = build_default_registry(mcp_tools=[_spec()])
    names = [item["function"]["name"] for item in registry.specs()]

    assert "mcp__exa__search" in names


def test_no_mcp_tools_is_the_same_as_before() -> None:
    """没配 MCP 的用户行为和 B1-3 之前完全一样。"""
    baseline = build_default_registry()
    explicit_none = build_default_registry(mcp_tools=None)

    assert baseline.names() == explicit_none.names()


def test_a_colliding_mcp_name_is_skipped_not_fatal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """手写的 spec 可能和内置工具撞名。让整轮 500 是最差的选择：
    模型少一个工具还能用别的，对话直接失败就什么都没有了。"""
    with caplog.at_level("WARNING", logger="lab.agent.tools"):
        registry = build_default_registry(mcp_tools=[_spec("calculate")])

    assert registry.get("calculate").description != "搜网页"
    assert "跳过重名的 MCP 工具：calculate" in caplog.text


def test_one_collision_does_not_drop_the_other_mcp_tools(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """撞名的那个跳过，没撞的必须还在 —— 否则"配了三台服务器只用上一台"。"""
    with caplog.at_level("WARNING", logger="lab.agent.tools"):
        registry = build_default_registry(mcp_tools=[_spec("calculate"), _spec("mcp__exa__search")])

    assert "mcp__exa__search" in registry.names()
    assert "跳过重名的 MCP 工具：calculate" in caplog.text


# -------------------------------------------------------- 2. 应用生命周期


class _FakeManager:
    """只实现 lifespan 用到的那几个成员。"""

    def __init__(
        self,
        *,
        start_error: BaseException | None = None,
        stop_error: BaseException | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.specs = [_spec()]
        self._start_error = start_error
        self._stop_error = stop_error

    async def start(self) -> None:
        self.calls.append("start")
        if self._start_error is not None:
            raise self._start_error

    async def stop(self) -> None:
        self.calls.append("stop")
        if self._stop_error is not None:
            raise self._stop_error

    def tool_specs(self) -> list[mgr.ToolSpec]:
        return list(self.specs)


@contextmanager
def _client(tmp_path: Any, manager: _FakeManager) -> Iterator[TestClient]:
    """建一个走到 lifespan 的客户端。

    两处要点：

    * `web_dist` 指到不存在的目录，避免挂载仓库里真实的 `web/dist`
      （那会让这个测试依赖"前端构建了没有"）。
    * **替身必须盖到 `with client` 结束**。`build_manager` 是在 lifespan 里
      才被查的（`main.py` 里那句函数内 import），所以 patch 要活到 lifespan
      真的跑起来那一刻；只在构造 `TestClient` 时 patch 是空转。
    """
    app = create_app(web_dist=tmp_path / "no-web-dist")
    with patch.object(mgr, "build_manager", lambda: manager):
        with TestClient(app) as client:
            yield client


def test_lifespan_starts_and_stops_the_manager(tmp_path: Any) -> None:
    """`with TestClient(...)` 才会走 lifespan；少了它 MCP 永远不连。"""
    manager = _FakeManager()

    with _client(tmp_path, manager):
        assert manager.calls == ["start"]

    assert manager.calls == ["start", "stop"]


def test_lifespan_exposes_the_manager_on_app_state(tmp_path: Any) -> None:
    """`agent_routes` 靠 `request.app.state.mcp_manager` 拿快照；
    名字对不上就是"永远没有 MCP 工具"，而且不报错。"""
    manager = _FakeManager()

    with _client(tmp_path, manager) as client:
        app = client.app
        assert isinstance(app, FastAPI)
        assert app.state.mcp_manager is manager


def test_manager_start_failure_does_not_stop_the_app(tmp_path: Any) -> None:
    """MCP 是增强功能：配置文件写坏了，网页还是得能打开。"""
    manager = _FakeManager(start_error=RuntimeError("配置文件坏了"))

    with _client(tmp_path, manager) as client:
        assert client.get("/healthz").status_code == 200

    assert manager.calls == ["start", "stop"]


def test_manager_stop_failure_survives_shutdown(tmp_path: Any) -> None:
    """退出时关不掉 MCP 不该让进程崩 —— 那会把真正的退出原因盖掉。"""
    manager = _FakeManager(stop_error=RuntimeError("子进程已经没了"))

    with _client(tmp_path, manager) as client:
        assert client.get("/healthz").status_code == 200

    assert manager.calls == ["start", "stop"]


def test_lifespan_is_wired_into_the_app() -> None:
    """`create_app` 必须把 `_mcp_lifespan` 传给 `FastAPI(lifespan=...)`。
    这条不依赖任何替身：漏接的话上面的用例全都不会执行到这个函数。"""
    from lab.api import main as main_module

    app = create_app(web_dist=None)
    assert app.router.lifespan_context is main_module._mcp_lifespan


def test_fake_manager_matches_the_real_one() -> None:
    """替身和真货的接口一旦漂移，上面几条就变成在测一个不存在的东西。"""
    real = mgr.McpManager(configs=[])
    fake = _FakeManager()

    for name in ("start", "stop", "tool_specs"):
        assert hasattr(real, name), name
        assert hasattr(fake, name), name


def test_registry_type_is_what_the_routes_expect() -> None:
    registry = build_default_registry(mcp_tools=[_spec()])
    assert isinstance(registry, ToolRegistry)
    assert len(registry.specs()) == len(build_default_registry().specs()) + 1

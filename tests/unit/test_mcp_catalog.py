"""MCP 工具目录：超额时收成「检索 + 调用」，审批工具不绕道。"""

from __future__ import annotations

import json
from typing import Any

from lab.agent.tools import (
    MCP_CALL_TOOL,
    MCP_FIND_TOOLS,
    ToolResult,
    ToolSpec,
    build_default_registry,
)


def _spec(name: str, *, needs_approval: bool = False) -> ToolSpec:
    async def handler(**arguments: Any) -> ToolResult:
        return ToolResult(
            content=f"{name}:{json.dumps(arguments, sort_keys=True, ensure_ascii=False)}"
        )

    return ToolSpec(
        name=name,
        description=f"{name} 工具，用来干 {name}",
        parameters={
            "type": "object",
            "properties": {"q": {"type": "string", "description": "查询词"}},
            "required": ["q"],
        },
        kind="write" if needs_approval else "read",
        handler=handler,
        needs_approval=needs_approval,
    )


def _strict_spec(name: str) -> ToolSpec:
    async def handler(q: str) -> ToolResult:
        return ToolResult(content=f"{name}:{q}")

    return ToolSpec(
        name=name,
        description=f"{name} 工具",
        parameters={"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]},
        kind="read",
        handler=handler,
    )


def _names(registry: Any) -> list[str]:
    return registry.names()


def test_small_catalog_keeps_direct_tools() -> None:
    registry = build_default_registry(
        mcp_tools=[_spec("mcp__srv__one"), _spec("mcp__srv__two")], mcp_catalog_limit=64
    )
    names = _names(registry)

    assert "mcp__srv__one" in names
    assert "mcp__srv__two" in names
    assert MCP_FIND_TOOLS not in names


def test_large_catalog_exposes_entry_points_and_keeps_approval_tools_direct() -> None:
    specs = [_spec(f"mcp__srv__tool{i}") for i in range(4)]
    specs.append(_spec("mcp__srv__write", needs_approval=True))
    registry = build_default_registry(mcp_tools=specs, mcp_catalog_limit=2)
    names = _names(registry)

    assert MCP_FIND_TOOLS in names
    assert MCP_CALL_TOOL in names
    # 审批工具必须仍然按原名直接暴露，否则等于用一个工具名绕过审批
    assert "mcp__srv__write" in names
    assert "mcp__srv__tool0" not in names


async def test_find_matching_tools() -> None:
    specs = [_spec(f"mcp__srv__weather{i}") for i in range(3)]
    specs.append(_spec("mcp__srv__calendar"))
    registry = build_default_registry(mcp_tools=specs, mcp_catalog_limit=1)

    result = await registry.invoke(MCP_FIND_TOOLS, {"query": "weather", "limit": 5})

    assert result.ok is True
    payload = json.loads(result.content)
    assert [tool["name"] for tool in payload["tools"]] == [
        "mcp__srv__weather0",
        "mcp__srv__weather1",
        "mcp__srv__weather2",
    ]
    assert payload["matched"] == 3
    assert payload["tools"][0]["parameters"]["properties"]["q"]["type"] == "string"


async def test_call_runs_the_read_tool_with_arguments() -> None:
    specs = [_spec(f"mcp__srv__tool{i}") for i in range(3)]
    registry = build_default_registry(mcp_tools=specs, mcp_catalog_limit=1)

    result = await registry.invoke(
        MCP_CALL_TOOL, {"tool": "mcp__srv__tool1", "arguments": {"q": "北京"}}
    )

    assert result.ok is True
    assert result.content == 'mcp__srv__tool1:{"q": "北京"}'


async def test_call_rejects_gated_tools_and_points_at_find() -> None:
    specs = [_spec(f"mcp__srv__tool{i}") for i in range(3)]
    specs.append(_spec("mcp__srv__write", needs_approval=True))
    registry = build_default_registry(mcp_tools=specs, mcp_catalog_limit=1)

    gated = await registry.invoke(MCP_CALL_TOOL, {"tool": "mcp__srv__write", "arguments": {}})
    assert gated.ok is False
    assert "工具目录里没有" in (gated.error or "")

    unknown = await registry.invoke(MCP_CALL_TOOL, {"tool": "nope"})
    assert unknown.ok is False
    assert MCP_FIND_TOOLS in (unknown.error or "")


async def test_call_with_wrong_arguments_is_a_readable_error() -> None:
    specs = [_strict_spec(f"mcp__srv__tool{i}") for i in range(3)]
    registry = build_default_registry(mcp_tools=specs, mcp_catalog_limit=1)

    result = await registry.invoke(
        MCP_CALL_TOOL, {"tool": "mcp__srv__tool1", "arguments": {"bogus": 1}}
    )

    assert result.ok is False
    assert "参数不匹配" in (result.error or "")


def test_disabled_limit_keeps_everything_direct() -> None:
    specs = [_spec(f"mcp__srv__tool{i}") for i in range(3)]
    registry = build_default_registry(mcp_tools=specs, mcp_catalog_limit=0)

    assert "mcp__srv__tool0" in _names(registry)
    assert MCP_FIND_TOOLS not in _names(registry)

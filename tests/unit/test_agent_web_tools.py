"""任务模式的两个网页工具：条件注册、结果形状与失败降级。"""

from __future__ import annotations

import pytest

from lab.agent import tools, web_tools
from lab.core.config import Settings
from lab.web.errors import WebUnavailable
from lab.web.searxng import WebResult, WebSearchReport


def _settings(**overrides: object) -> Settings:
    return Settings.model_validate(
        {"_env_file": None, "web_search_base_url": "http://searxng.test", **overrides}
    )


def _report() -> WebSearchReport:
    return WebSearchReport(
        query="物理",
        results=(WebResult(title="甲", url="https://a.example/1", snippet="摘要"),),
        elapsed_ms=7,
    )


def test_registry_registers_web_tools_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lab.core.config.get_settings", lambda: _settings())
    registry = tools.build_default_registry()
    assert registry.get("web_search").kind == "read"
    assert registry.get("web_fetch").needs_approval is False
    assert registry.timeout_for("web_search", 30.0) > 0


def test_registry_skips_web_tools_without_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "lab.core.config.get_settings",
        lambda: Settings.model_validate({"_env_file": None, "web_search_base_url": ""}),
    )
    names = tools.build_default_registry().names()
    assert "web_search" not in names
    assert "web_fetch" not in names


async def test_web_search_tool_formats_results(monkeypatch: pytest.MonkeyPatch) -> None:
    specs = {spec.name: spec for spec in web_tools.build_web_tool_specs(_settings())}
    monkeypatch.setattr("lab.agent.web_tools.search", lambda *args, **kwargs: _report())
    result = await specs["web_search"].handler(query="物理")
    assert result.ok
    assert "https://a.example/1" in result.content
    assert result.data is not None
    assert result.data["count"] == 1


async def test_web_search_tool_reports_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    specs = {spec.name: spec for spec in web_tools.build_web_tool_specs(_settings())}

    def boom(*args: object, **kwargs: object) -> object:
        raise WebUnavailable("连不上 SearXNG")

    monkeypatch.setattr("lab.agent.web_tools.search", boom)
    result = await specs["web_search"].handler(query="物理")
    assert not result.ok
    assert result.error is not None
    assert "网页搜索失败" in result.error


async def test_web_fetch_tool_truncates_to_requested_chars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lab.web.fetch import FetchResult

    specs = {spec.name: spec for spec in web_tools.build_web_tool_specs(_settings())}
    monkeypatch.setattr(
        "lab.agent.web_tools.fetch_markdown",
        lambda *args, **kwargs: FetchResult(
            url="https://a.example/",
            title="甲",
            markdown="正文" * 2000,
            bytes_read=10,
            truncated=False,
        ),
    )
    result = await specs["web_fetch"].handler(url="https://a.example/", max_chars=1000)
    assert result.ok
    assert len(result.content) < 1200
    assert result.data is not None
    assert result.data["truncated"] is True

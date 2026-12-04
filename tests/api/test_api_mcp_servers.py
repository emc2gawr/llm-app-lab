"""W8-F2：MCP 服务器 CRUD 路由 + 探测。

这一层的失败模式是「配置写进去了但界面显示得不对」，所以测试盯三件事：
① 密钥永不出现在任何响应里（哪怕是 detail 或报错信息）；
② PATCH 的 env 三种语义（不传/空字典/非空）分别对应 不动/清空/替换；
③ 写操作之后 reload 真的被调用，且 reload 失败不会让写操作变失败。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from lab import audit
from lab.api.main import create_app
from lab.mcp import config as mc
from lab.mcp.client import McpConnectionError


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """隔离配置、审计库和外部 MCP 传输。"""
    target = tmp_path / "mcp-servers.json"
    monkeypatch.setattr(mc, "servers_path", lambda: target)
    # 写操作现在会落审计，同 provider 测试一样隔离到本用例的临时库。
    monkeypatch.setattr(audit, "database_path", lambda: tmp_path / "audit.sqlite3")

    async def offline_connection(*_args: object, **_kwargs: object) -> None:
        raise McpConnectionError("测试服务器未连接")

    monkeypatch.setattr("lab.mcp.manager.open_connection", offline_connection)
    monkeypatch.setattr("lab.mcp.client.open_connection", offline_connection)
    yield


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as instance:
        yield instance


def _create(client: TestClient, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "fs",
        "label": "本地文件",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
    }
    payload.update(overrides)
    response = client.post("/admin/mcp-servers", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


# ------------------------------------------------------------------ 列表


def test_list_is_empty_before_anything_is_configured(client: TestClient) -> None:
    body = client.get("/admin/mcp-servers").json()
    assert body["servers"] == []
    assert body["problems"] == []
    # 前端靠这三个字段就地校验，不用把规则复制一份到 TS 里。
    assert body["transports"] == ["http", "stdio"]
    assert set(body["kinds"]) == {"dangerous", "read", "write"}
    assert body["max_servers"] == mc.MAX_SERVERS
    assert body["default_timeout_s"] == mc.DEFAULT_TIMEOUT_S


def test_list_never_returns_plaintext_env(client: TestClient) -> None:
    _create(
        client,
        id="tavily",
        command="npx",
        args=["-y", "tavily-mcp"],
        env={"TAVILY_API_KEY": "tvly-live-abcdef123456"},
    )
    raw = client.get("/admin/mcp-servers").text
    assert "tvly-live-abcdef123456" not in raw
    # 末四位留着，用户能认出「填过哪个」，但拿不回原文。
    server = client.get("/admin/mcp-servers").json()["servers"][0]
    assert server["env_keys"] == ["TAVILY_API_KEY"]
    assert server["env_hints"]["TAVILY_API_KEY"].endswith("3456")
    assert server["has_env"] is True


def test_list_includes_the_config_path_so_users_can_find_the_file(client: TestClient) -> None:
    body = client.get("/admin/mcp-servers").json()
    assert body["config_path"].endswith("mcp-servers.json")


def test_broken_records_show_up_as_problems_not_as_servers(client: TestClient) -> None:
    mc.servers_path().write_text(
        '{"version": 1, "servers": [{"id": "ok-id", "command": "npx"},'
        ' {"id": "BAD ID", "command": "npx"}]}',
        encoding="utf-8",
    )
    body = client.get("/admin/mcp-servers").json()
    assert [item["id"] for item in body["servers"]] == ["ok-id"]
    assert body["problems"], "坏记录必须被单独报出来，不能静默丢掉"


# ------------------------------------------------------------------ 新增


def test_create_returns_the_public_shape(client: TestClient) -> None:
    body = _create(client)
    server = body["server"]
    assert server["id"] == "fs"
    assert server["label"] == "本地文件"
    assert server["transport"] == "stdio"
    assert server["command"] == "npx"
    assert server["enabled"] is True
    assert server["kind"] == "read"
    assert server["timeout_s"] == mc.DEFAULT_TIMEOUT_S
    assert "env" not in server, "公开形态里不能有明文字典，只有 env_keys/env_hints"


def test_create_persists_to_disk_so_a_restart_keeps_it(client: TestClient) -> None:
    _create(client)
    saved = mc.load_all()
    assert [item.id for item in saved] == ["fs"]


def test_create_rejects_a_bad_id_with_422(client: TestClient) -> None:
    response = client.post(
        "/admin/mcp-servers", json={"id": "BAD ID", "command": "npx", "transport": "stdio"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_mcp_server"


def test_create_rejects_stdio_without_a_command(client: TestClient) -> None:
    response = client.post(
        "/admin/mcp-servers", json={"id": "fs", "transport": "stdio", "command": "   "}
    )
    assert response.status_code == 422
    assert "command" in response.json()["error"]["message"]


def test_create_rejects_http_with_a_command(client: TestClient) -> None:
    """http 传输不启子进程，留着 command 会让用户以为它生效了。"""
    response = client.post(
        "/admin/mcp-servers",
        json={"id": "web", "transport": "http", "url": "https://x/mcp", "command": "npx"},
    )
    assert response.status_code == 422


def test_create_refuses_a_duplicate_id_with_409(client: TestClient) -> None:
    _create(client)
    response = client.post(
        "/admin/mcp-servers", json={"id": "fs", "transport": "stdio", "command": "other"}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "mcp_server_conflict"


def test_create_does_not_overwrite_an_existing_server(client: TestClient) -> None:
    """409 之后磁盘上必须还是原来那份 —— upsert 遇到同 id 是整体替换。"""
    _create(client, env={"K": "keep-me"})
    client.post(
        "/admin/mcp-servers",
        json={"id": "fs", "transport": "stdio", "command": "hijacked", "env": {"K": "new"}},
    )
    saved = mc.get_one("fs")
    assert saved is not None
    assert saved.command == "npx"
    assert saved.env == {"K": "keep-me"}


def test_create_stops_at_max_servers(client: TestClient) -> None:
    for index in range(mc.MAX_SERVERS):
        _create(client, id=f"srv-{index}")
    response = client.post(
        "/admin/mcp-servers", json={"id": "one-too-many", "command": "npx", "transport": "stdio"}
    )
    assert response.status_code == 422
    assert str(mc.MAX_SERVERS) in response.json()["error"]["message"]


# ------------------------------------------------------------------ 修改


def test_patch_without_env_keeps_the_stored_secrets(client: TestClient) -> None:
    _create(client, env={"K": "secret-value"})
    response = client.patch("/admin/mcp-servers/fs", json={"label": "改了名字"})
    assert response.status_code == 200
    saved = mc.get_one("fs")
    assert saved is not None
    assert saved.label == "改了名字"
    assert saved.env == {"K": "secret-value"}, "不传 env 必须表示「别动我的密钥」"


def test_patch_with_an_empty_env_clears_it(client: TestClient) -> None:
    _create(client, env={"K": "secret-value"})
    response = client.patch("/admin/mcp-servers/fs", json={"env": {}})
    assert response.status_code == 200
    saved = mc.get_one("fs")
    assert saved is not None
    assert saved.env == {}, "传 {} 必须表示「清空」，与不传区分开"


def test_patch_replaces_the_whole_env_rather_than_merging(client: TestClient) -> None:
    """env 没法做「只改某一个键」—— 那要求我们先把原文回传给前端。"""
    _create(client, env={"A": "1", "B": "2"})
    client.patch("/admin/mcp-servers/fs", json={"env": {"A": "9"}})
    saved = mc.get_one("fs")
    assert saved is not None
    assert saved.env == {"A": "9"}


def test_patch_can_disable_a_server(client: TestClient) -> None:
    _create(client)
    body = client.patch("/admin/mcp-servers/fs", json={"enabled": False}).json()
    assert body["server"]["enabled"] is False
    assert mc.enabled_servers() == []


def test_patch_validates_the_merged_result_not_only_the_payload(client: TestClient) -> None:
    """把 transport 改成 http 但没给 url 时，合并后的对象仍然不合法。"""
    _create(client)
    response = client.patch("/admin/mcp-servers/fs", json={"transport": "http"})
    assert response.status_code == 422


def test_patch_unknown_server_is_404(client: TestClient) -> None:
    response = client.patch("/admin/mcp-servers/nope", json={"label": "x"})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "mcp_server_not_found"


# ------------------------------------------------------------------ 删除


def test_delete_removes_it(client: TestClient) -> None:
    _create(client)
    assert client.delete("/admin/mcp-servers/fs").status_code == 200
    assert mc.get_one("fs") is None


def test_delete_unknown_is_404(client: TestClient) -> None:
    response = client.delete("/admin/mcp-servers/nope")
    assert response.status_code == 404


# ------------------------------------------------------------------ reload


class _FakeManager:
    def __init__(self, *, raises: Exception | None = None) -> None:
        self.calls: list[str] = []
        self._raises = raises

    async def reload(self) -> None:
        self.calls.append("reload")
        if self._raises is not None:
            raise self._raises

    def diagnostics(self) -> list[Any]:
        return []


def _with_manager(client: TestClient, manager: _FakeManager) -> None:
    """把替身塞进 app.state —— 管理器本来就在 lifespan 里挂在那个位置。"""
    client.app.state.mcp_manager = manager  # type: ignore[attr-defined]


def test_create_reloads_the_running_manager(client: TestClient) -> None:
    manager = _FakeManager()
    _with_manager(client, manager)
    _create(client)
    assert manager.calls == ["reload"], "不 reload 的话界面里加了服务器，对话里还是看不到"


def test_patch_and_delete_also_reload(client: TestClient) -> None:
    _create(client)
    manager = _FakeManager()
    _with_manager(client, manager)
    client.patch("/admin/mcp-servers/fs", json={"label": "x"})
    client.delete("/admin/mcp-servers/fs")
    assert manager.calls == ["reload", "reload"]


def test_a_failed_reload_does_not_fail_the_write(client: TestClient) -> None:
    """配置已经落盘了。reload 失败只是「这台连不上」，不该让保存变成失败。"""
    _with_manager(client, _FakeManager(raises=RuntimeError("boom")))
    response = client.post(
        "/admin/mcp-servers", json={"id": "fs", "transport": "stdio", "command": "npx"}
    )
    assert response.status_code == 201
    assert response.json()["reload_error"].startswith("RuntimeError")
    assert mc.get_one("fs") is not None


# ------------------------------------------------------------------ 探测


def test_probe_reports_success_with_the_discovered_tools(client: TestClient) -> None:
    _create(client)

    class _Connection:
        async def list_tools(self) -> list[Any]:
            return [
                type("T", (), {"name": "read_text_file"})(),
                type("T", (), {"name": "list_directory"})(),
            ]

        async def close(self) -> None:
            self.closed = True

    connection = _Connection()

    async def fake_open(config: Any, **_: Any) -> Any:
        return connection

    with patch("lab.mcp.client.open_connection", fake_open):
        body = client.post("/admin/mcp-servers/fs/probe").json()

    assert body["ok"] is True
    assert body["tools"] == ["list_directory", "read_text_file"]


def test_probe_always_closes_the_connection(client: TestClient) -> None:
    """探测是最常被点的按钮，每点一次漏一个 node 子进程就攒成了孤儿。"""
    _create(client)
    closed: list[bool] = []

    class _Connection:
        async def list_tools(self) -> list[Any]:
            raise RuntimeError("列工具时炸了")

        async def close(self) -> None:
            closed.append(True)

    async def fake_open(config: Any, **_: Any) -> Any:
        return _Connection()

    with patch("lab.mcp.client.open_connection", fake_open):
        body = client.post("/admin/mcp-servers/fs/probe").json()

    assert body["ok"] is False
    assert closed == [True], "连不上时也要关，否则每次点测试都漏一个进程"


def test_probe_turns_a_connection_failure_into_ok_false(client: TestClient) -> None:
    _create(client)

    async def fake_open(config: Any, **_: Any) -> Any:
        raise McpConnectionError("握手没完成", detail="服务器输出：\n  Cannot find module")

    with patch("lab.mcp.client.open_connection", fake_open):
        body = client.post("/admin/mcp-servers/fs/probe").json()

    assert body["ok"] is False
    assert body["error"] == "握手没完成"
    assert "Cannot find module" in (body["detail"] or "")


def test_probe_refuses_a_disabled_server_without_connecting(client: TestClient) -> None:
    _create(client, enabled=False)
    called: list[bool] = []

    async def fake_open(config: Any, **_: Any) -> Any:
        called.append(True)
        return None

    with patch("lab.mcp.client.open_connection", fake_open):
        body = client.post("/admin/mcp-servers/fs/probe").json()

    assert body["ok"] is False
    assert "停用" in (body["error"] or "")
    assert called == [], "停用的服务器不该白起一个进程"


def test_probe_unknown_server_is_404(client: TestClient) -> None:
    assert client.post("/admin/mcp-servers/nope/probe").status_code == 404


def test_probe_is_a_post_so_proxies_do_not_cache_it(client: TestClient) -> None:
    """它会真的起一个子进程。GET 会被预取和缓存重放。"""
    _create(client)
    assert client.get("/admin/mcp-servers/fs/probe").status_code == 405


# ------------------------------------------------------------------ 鉴权与文档


def test_every_endpoint_requires_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    from lab.core.config import get_settings

    monkeypatch.setenv("API_TOKEN", "s3cret-f2")
    # 必须在 create_app() 之前生效，而且 lru_cache 里可能已经有上一次的 Settings，
    # 所以清一次；finally 里再清一次，避免污染后续用例。
    get_settings.cache_clear()
    try:
        with TestClient(create_app()) as guarded:
            for method, path in (
                ("get", "/admin/mcp-servers"),
                ("post", "/admin/mcp-servers"),
                ("patch", "/admin/mcp-servers/fs"),
                ("delete", "/admin/mcp-servers/fs"),
                ("post", "/admin/mcp-servers/fs/probe"),
            ):
                kwargs: dict[str, Any] = {"json": {}} if method in {"post", "patch"} else {}
                response = getattr(guarded, method)(path, **kwargs)
                assert response.status_code == 401, f"{method} {path} 漏了鉴权"
            # 带上令牌就能用（401 不是因为别的什么原因）。
            assert (
                guarded.get("/admin/mcp-servers", headers={"X-API-Token": "s3cret-f2"}).status_code
                == 200
            )
    finally:
        monkeypatch.delenv("API_TOKEN", raising=False)
        get_settings.cache_clear()


def test_endpoints_are_in_the_openapi_document(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert "post" in paths["/admin/mcp-servers"]
    assert "patch" in paths["/admin/mcp-servers/{server_id}"]
    assert "delete" in paths["/admin/mcp-servers/{server_id}"]
    assert "post" in paths["/admin/mcp-servers/{server_id}/probe"]


def test_diagnostics_are_attached_to_the_matching_server(client: TestClient) -> None:
    _create(client)
    _create(
        client,
        id="web",
        transport="http",
        url="https://example.invalid/mcp",
        command="",
        args=[],
    )

    class _Diagnostic:
        def __init__(self, server_id: str, connected: bool) -> None:
            self.server_id = server_id
            self._connected = connected

        def to_public(self) -> dict[str, Any]:
            return {"server_id": self.server_id, "connected": self._connected, "tool_count": 3}

    class _Manager:
        async def reload(self) -> None:
            return None

        def diagnostics(self) -> list[Any]:
            return [_Diagnostic("fs", True), _Diagnostic("web", False)]

    _with_manager(client, _Manager())  # type: ignore[arg-type]
    servers = {item["id"]: item for item in client.get("/admin/mcp-servers").json()["servers"]}
    assert servers["fs"]["diagnostic"]["connected"] is True
    assert servers["web"]["diagnostic"]["connected"] is False


def test_list_still_works_without_a_manager(client: TestClient) -> None:
    """管理器未挂载时仍可读取已有配置。"""
    _create(client)
    del client.app.state.mcp_manager  # type: ignore[attr-defined]
    assert client.get("/admin/mcp-servers").json()["servers"][0]["diagnostic"] is None


# ------------------------------------------------------------------ J1 审计


def _config_changes(client: TestClient, target: str) -> list[dict[str, Any]]:
    body = client.get(
        "/admin/audit",
        params={"action": "config.change", "target": target, "limit": 50},
    ).json()
    events: list[dict[str, Any]] = body["events"]
    return events


def test_create_records_config_change_and_hides_env(client: TestClient) -> None:
    _create(client, env={"API_KEY": "sk-mcp-secret-9999"})

    (event,) = _config_changes(client, "fs")

    assert event["action"] == "config.change"
    assert event["outcome"] == "ok"
    assert "新增 MCP 服务器 fs" in event["detail"]
    assert "env" in event["data"]["fields"]
    assert event["data"]["env"] == "set"
    dumped = json.dumps(event, ensure_ascii=False)
    # 红线：env 里的密钥与命令参数都不许进审计
    assert "sk-mcp-secret-9999" not in dumped
    assert "server-filesystem" not in dumped


def test_update_records_touched_fields_and_env_flag(client: TestClient) -> None:
    _create(client)

    assert client.patch("/admin/mcp-servers/fs", json={"label": "改名"}).status_code == 200
    latest = _config_changes(client, "fs")[0]
    assert latest["data"]["fields"] == ["label"]
    assert latest["data"]["env"] == "unchanged"

    assert client.patch("/admin/mcp-servers/fs", json={"env": {}}).status_code == 200
    latest = _config_changes(client, "fs")[0]
    assert latest["data"]["fields"] == ["env"]
    assert latest["data"]["env"] == "set"


def test_delete_records_config_change(client: TestClient) -> None:
    _create(client)

    assert client.delete("/admin/mcp-servers/fs").status_code == 200

    latest = _config_changes(client, "fs")[0]
    assert "删除 MCP 服务器 fs" in latest["detail"]
    assert latest["data"]["fields"] == []


def test_probe_is_not_a_config_change(client: TestClient) -> None:
    _create(client)

    client.post("/admin/mcp-servers/fs/probe")

    # probe 是读探测（跑一次连接看工具列表），不落 config.change
    assert len(_config_changes(client, "fs")) == 1


def test_rejected_writes_do_not_record(client: TestClient) -> None:
    _create(client)
    before = len(_config_changes(client, "fs"))

    assert client.post("/admin/mcp-servers", json={"id": "fs", "command": "npx"}).status_code == 409
    assert client.patch("/admin/mcp-servers/nope", json={"label": "x"}).status_code == 404

    assert len(_config_changes(client, "fs")) == before

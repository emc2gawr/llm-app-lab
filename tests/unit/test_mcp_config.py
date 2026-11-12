"""W8-B1-2：MCP 配置层的测试。

这一层的测试比 providers 层更较真，因为**失败形态不一样**：provider 配错会在
第一次请求时报错，用户当场看见；MCP 服务器配错的表现是「工具列表里少了几个
工具」，看起来一切正常。所以这里大量用例是在钉住「配了却不会生效」的写法必须
被拒绝，而不是被静默接受。
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from lab.core.errors import ConfigError
from lab.mcp import config as mc

#: `isolated` 夹具会把 `mc.servers_path` 整个换掉，所以「这个函数本身算得对不对」
#: 只能在 import 时先抓住真函数，否则测到的永远是那个 lambda。
_REAL_SERVERS_PATH = mc.servers_path

# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """把配置文件指到 tmp_path，绝不碰开发机真实的 `data/mcp-servers.json`。"""
    data_dir = tmp_path / "labdata"
    monkeypatch.setattr(mc, "servers_path", lambda: data_dir / "mcp-servers.json")
    return data_dir


def _stdio(**overrides: Any) -> mc.McpServerConfig:
    """一个合法的 stdio 服务器，便于只改一处就构成反例。"""
    base: dict[str, Any] = {
        "id": "tavily",
        "label": "Tavily 搜索",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "tavily-mcp@latest"],
        "env": {"TAVILY_API_KEY": "tvly-live-abcdef123456"},
    }
    base.update(overrides)
    return mc.McpServerConfig(**base)


def _http(**overrides: Any) -> mc.McpServerConfig:
    base: dict[str, Any] = {
        "id": "self-hosted",
        "label": "自建服务",
        "transport": "http",
        "url": "http://127.0.0.1:3001/mcp",
    }
    base.update(overrides)
    return mc.McpServerConfig(**base)


def _write(data_dir: Path, payload: object) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    (data_dir / "mcp-servers.json").write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# 1) 工具名前缀：这是「不静默覆盖」的地基
# ---------------------------------------------------------------------------


def test_tool_name_prefixes_the_server_id() -> None:
    assert mc.tool_name("tavily", "search") == "mcp__tavily__search"


def test_two_servers_with_the_same_tool_stay_distinct() -> None:
    """两个服务器各有一个 `search`，拼出来的名字必须不同。

    这一条是整个前缀设计的理由：如果两个名字相同，`ToolRegistry.register` 会抛
    `ValueError`（启动失败），而「顺手」改成后者覆盖前者就会**静默只用一家**。
    """
    first = mc.tool_name("tavily", "search")
    second = mc.tool_name("brave", "search")
    assert first != second
    assert first == "mcp__tavily__search"
    assert second == "mcp__brave__search"


def test_server_id_cannot_contain_underscores_so_names_never_collide() -> None:
    """id 不含下划线 → 「第一个 `__` 就是 id 的结尾」永远成立。

    如果 id 允许下划线，`(id="a__b", tool="c")` 与 `(id="a", tool="b__c")` 会拼出
    同一个 `mcp__a__b__c`，两条配置里的一条会被静默丢掉。
    """
    config = _stdio(id="a__b")
    with pytest.raises(ConfigError) as excinfo:
        config.validate()
    assert "不能有下划线" in (excinfo.value.detail or "")


@pytest.mark.parametrize("bad_id", ["", "Tavily", "1tavily", "tav ily", "-tavily", "a" * 33])
def test_invalid_server_ids_are_rejected(bad_id: str) -> None:
    with pytest.raises(ConfigError):
        _stdio(id=bad_id).validate()


# ---------------------------------------------------------------------------
# 2) transport 校验：配错 = 静默不连
# ---------------------------------------------------------------------------


def test_stdio_requires_a_command() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _stdio(command="").validate()
    assert excinfo.value.message == "stdio 服务器缺少 command"
    assert "npx" in (excinfo.value.detail or "")


def test_http_requires_a_url() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _http(url="").validate()
    assert excinfo.value.message == "http 服务器缺少 url"


def test_stdio_with_a_url_is_rejected() -> None:
    """填了 URL 但 transport 还是默认的 stdio —— 用户以为在连 HTTP。"""
    with pytest.raises(ConfigError) as excinfo:
        _stdio(url="http://127.0.0.1:3001/mcp").validate()
    assert "transport 改成 http" in (excinfo.value.detail or "")


def test_http_with_a_command_is_rejected() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _http(command="npx").validate()
    assert "transport 改成 stdio" in (excinfo.value.detail or "")


def test_http_with_env_is_rejected() -> None:
    """http 不启子进程，env 无处可用 —— 留着会让用户以为配好了。"""
    with pytest.raises(ConfigError) as excinfo:
        _http(env={"API_KEY": "x"}).validate()
    assert "不支持 args / env" in excinfo.value.message


def test_http_with_args_is_rejected() -> None:
    with pytest.raises(ConfigError):
        _http(args=["--port=3001"]).validate()


def test_unknown_transport_is_rejected() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _stdio(transport="websocket").validate()
    assert "不支持" in excinfo.value.message


def test_http_url_must_be_http_or_https() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _http(url="ftp://127.0.0.1/mcp").validate()
    assert "http://" in excinfo.value.message


# ---------------------------------------------------------------------------
# 3) env 与 args 的细节
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_key", ["my-key", "1KEY", "", "KEY KEY", "K.EY"])
def test_invalid_env_keys_are_rejected(bad_key: str) -> None:
    with pytest.raises(ConfigError) as excinfo:
        _stdio(env={bad_key: "x"}).validate()
    assert "环境变量名不合法" in excinfo.value.message


def test_env_values_must_be_strings() -> None:
    """JSON 里写 `"PORT": 3001` 会变成 int，子进程拿到的是 `str(3001)`。

    宽容处理会让「我配的是 3001，怎么变成 '3001' 了」变成无解之谜，直接报错更好。
    """
    with pytest.raises(ConfigError) as excinfo:
        _stdio(env={"PORT": 3001}).validate()
    assert "必须是字符串" in excinfo.value.message


def test_args_must_be_a_list_of_strings() -> None:
    with pytest.raises(ConfigError):
        _stdio(args="not-a-list").validate()
    with pytest.raises(ConfigError):
        _stdio(args=["ok", 2]).validate()


def test_args_are_not_stripped() -> None:
    """参数的空白可能是它的一部分（`--pattern "a b"`）。"""
    config = _stdio(args=["  --pattern=a b  "])
    config.validate()
    assert config.args == ["  --pattern=a b  "]


def test_label_falls_back_to_id_when_blank() -> None:
    config = _stdio(label="   ")
    config.validate()
    assert config.label == "tavily"


def test_default_timeout_is_sixty_seconds() -> None:
    """30 秒是给本地函数的预算，MCP 冷启动一个 `npx` 就可能超。"""
    config = _stdio()
    config.validate()
    assert config.timeout_s == 60.0
    assert config.timeout_s == mc.DEFAULT_TIMEOUT_S


@pytest.mark.parametrize("bad_timeout", [0, -1, 0.5, 601, "abc", None, True, float("nan")])
def test_invalid_timeouts_are_rejected(bad_timeout: object) -> None:
    with pytest.raises(ConfigError):
        _stdio(timeout_s=bad_timeout).validate()


def test_timeout_accepts_a_numeric_string_from_hand_edited_json() -> None:
    """手改 JSON 时 `"timeout_s": "90"` 很常见，能无损转成数字就接受。"""
    config = _stdio(timeout_s="90")
    config.validate()
    assert config.timeout_s == 90.0


def test_invalid_kind_is_rejected() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _stdio(kind="admin").validate()
    assert "不支持的工具分级" in excinfo.value.message


# ---------------------------------------------------------------------------
# 4) 密钥不外泄
# ---------------------------------------------------------------------------


def test_public_form_never_exposes_env_values() -> None:
    config = _stdio(env={"TAVILY_API_KEY": "tvly-live-abcdef123456"})
    config.validate()
    public = config.to_public()
    assert "TAVILY_API_KEY" in public["env_keys"]
    assert public["env_hints"]["TAVILY_API_KEY"] == "tvl…3456"
    # 整个响应的字符串里不能出现密钥的任何长片段
    flattened = json.dumps(public, ensure_ascii=False)
    assert "abcdef" not in flattened
    assert "tvly-live" not in flattened


def test_file_form_keeps_the_plaintext_key() -> None:
    """落盘必须留明文 —— 不然重启后连不上服务器。"""
    config = _stdio(env={"TAVILY_API_KEY": "tvly-live-abcdef123456"})
    assert config.to_file()["env"]["TAVILY_API_KEY"] == "tvly-live-abcdef123456"


def test_public_form_masks_credentials_in_the_url_query() -> None:
    """MCP 的 HTTP 服务器常把密钥放 query string，只看 env 会从后门漏出去。"""
    config = _http(url="https://mcp.example.com/mcp?apiKey=sk-live-secret")
    config.validate()
    public = config.to_public()
    assert public["url"] == "https://mcp.example.com/mcp?…"
    assert "sk-live-secret" not in json.dumps(public, ensure_ascii=False)


def test_public_form_masks_the_password_in_userinfo() -> None:
    config = _http(url="https://user:hunter2@mcp.example.com/mcp")
    config.validate()
    assert config.to_public()["url"] == "https://user:…@mcp.example.com/mcp"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://mcp.example.com/mcp", "https://mcp.example.com/mcp"),
        ("https://mcp.example.com/mcp?k=v", "https://mcp.example.com/mcp?…"),
        ("https://user@host/mcp", "https://user@host/mcp"),
        ("https://user:pw@host/mcp", "https://user:…@host/mcp"),
        ("", ""),
    ],
)
def test_mask_url(raw: str, expected: str) -> None:
    assert mc.mask_url(raw) == expected


# ---------------------------------------------------------------------------
# 5) 读写文件：损坏时的降级策略
# ---------------------------------------------------------------------------


def test_missing_file_is_not_an_error(isolated: Path) -> None:
    """首次启动的正常状态。"""
    configs, problems = mc.load_with_problems()
    assert configs == []
    assert problems == []


def test_round_trip_through_the_file(isolated: Path) -> None:
    config = _stdio()
    config.validate()
    mc.save_all([config])
    loaded = mc.load_all()
    assert len(loaded) == 1
    assert loaded[0].id == "tavily"
    assert loaded[0].env["TAVILY_API_KEY"] == "tvly-live-abcdef123456"


def test_saved_file_is_written_with_lf_and_a_trailing_newline(isolated: Path) -> None:
    config = _stdio()
    config.validate()
    mc.save_all([config])
    raw = (isolated / "mcp-servers.json").read_bytes()
    assert b"\r\n" not in raw
    assert raw.endswith(b"\n")


def test_saved_file_is_0600(isolated: Path) -> None:
    config = _stdio()
    config.validate()
    mc.save_all([config])
    mode = stat.S_IMODE(os.stat(isolated / "mcp-servers.json").st_mode)
    assert mode == 0o600


def test_file_layout_has_a_version_field(isolated: Path) -> None:
    config = _stdio()
    config.validate()
    mc.save_all([config])
    payload = json.loads((isolated / "mcp-servers.json").read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert [s["id"] for s in payload["servers"]] == ["tavily"]


def test_a_broken_record_does_not_wipe_the_whole_file(isolated: Path) -> None:
    """手改文件时多一个逗号是常态，不能因此让所有服务器一起消失。"""
    _write(
        isolated,
        {
            "version": 1,
            "servers": [
                {"id": "good", "transport": "stdio", "command": "npx"},
                {"id": "good-too", "transport": "stdio"},  # 缺 command
                "not-an-object",
            ],
        },
    )
    configs, problems = mc.load_with_problems()
    assert [c.id for c in configs] == ["good"]
    assert len(problems) == 2
    assert "第 2 个" in problems[0] and "command" in problems[0]
    assert "第 3 个" in problems[1] and "不是一个对象" in problems[1]


def test_a_record_with_unknown_fields_is_rejected(isolated: Path) -> None:
    """拼错字段名（`timeout_seconds`）的后果是「写了但没生效」。"""
    _write(
        isolated,
        {
            "version": 1,
            "servers": [
                {"id": "tavily", "transport": "stdio", "command": "npx", "timeout_seconds": 90}
            ],
        },
    )
    configs, problems = mc.load_with_problems()
    assert configs == []
    assert "不认识的字段" in problems[0]
    assert "timeout_seconds" in problems[0]


def test_a_corrupt_file_reports_why_instead_of_looking_empty(isolated: Path) -> None:
    """整份文件坏了却只返回空列表，用户会以为配置被删了。"""
    _write(isolated, "{ this is not json")
    configs, problems = mc.load_with_problems()
    assert configs == []
    assert len(problems) == 1
    assert "不是合法 JSON" in problems[0]


def test_missing_servers_array_is_reported(isolated: Path) -> None:
    _write(isolated, {"version": 1})
    configs, problems = mc.load_with_problems()
    assert configs == []
    assert "缺少 servers 数组" in problems[0]


def test_non_object_toplevel_is_reported(isolated: Path) -> None:
    _write(isolated, [{"id": "x"}])
    _, problems = mc.load_with_problems()
    assert "顶层应该是一个对象" in problems[0]


def test_duplicate_ids_keep_the_first_and_say_why(isolated: Path) -> None:
    """重名会让工具名撞车，必须挑一个并说清另一个为什么没了。"""
    _write(
        isolated,
        {
            "version": 1,
            "servers": [
                {"id": "tavily", "transport": "stdio", "command": "first"},
                {"id": "tavily", "transport": "stdio", "command": "second"},
            ],
        },
    )
    configs, problems = mc.load_with_problems()
    assert len(configs) == 1
    assert configs[0].command == "first"
    assert "ID 重复" in problems[0]


def test_enabled_accepts_the_string_false_that_hand_editing_produces(
    isolated: Path,
) -> None:
    """`bool("false")` 是 True —— 手写 `"enabled": "false"` 会被读成启用。"""
    _write(
        isolated,
        {
            "version": 1,
            "servers": [
                {"id": "off", "transport": "stdio", "command": "npx", "enabled": "false"},
            ],
        },
    )
    configs = mc.load_all()
    assert len(configs) == 1
    assert configs[0].enabled is False


def test_a_nonsense_enabled_value_is_reported(isolated: Path) -> None:
    _write(
        isolated,
        {
            "version": 1,
            "servers": [
                {"id": "x", "transport": "stdio", "command": "npx", "enabled": "maybe"},
            ],
        },
    )
    configs, problems = mc.load_with_problems()
    assert configs == []
    assert "enabled 必须是 true / false" in problems[0]


def test_a_non_integer_created_at_is_reported(isolated: Path) -> None:
    _write(
        isolated,
        {
            "version": 1,
            "servers": [
                {"id": "x", "transport": "stdio", "command": "npx", "created_at": "yesterday"},
            ],
        },
    )
    _, problems = mc.load_with_problems()
    assert "created_at 必须是整数" in problems[0]


def test_too_many_servers_is_capped_with_a_problem(isolated: Path) -> None:
    _write(
        isolated,
        {
            "version": 1,
            "servers": [
                {"id": f"s{i}", "transport": "stdio", "command": "npx"}
                for i in range(mc.MAX_SERVERS + 3)
            ],
        },
    )
    configs, problems = mc.load_with_problems()
    assert len(configs) == mc.MAX_SERVERS
    assert any("数量超过" in p for p in problems)


def test_http_server_survives_the_round_trip(isolated: Path) -> None:
    config = _http(url="https://mcp.example.com/mcp?apiKey=sk-live-secret")
    config.validate()
    mc.save_all([config])
    loaded = mc.load_all()
    assert len(loaded) == 1
    assert loaded[0].transport == "http"
    assert loaded[0].url == "https://mcp.example.com/mcp?apiKey=sk-live-secret"


# ---------------------------------------------------------------------------
# 6) CRUD
# ---------------------------------------------------------------------------


def test_upsert_inserts_then_replaces(isolated: Path) -> None:
    first = _stdio(label="第一版")
    first.validate()
    mc.upsert(first)
    second = _stdio(label="第二版")
    second.validate()
    mc.upsert(second)
    loaded = mc.load_all()
    assert len(loaded) == 1
    assert loaded[0].label == "第二版"


def test_upsert_keeps_the_user_s_ordering(isolated: Path) -> None:
    for sid in ("alpha", "beta", "gamma"):
        config = _stdio(id=sid)
        config.validate()
        mc.upsert(config)
    assert [c.id for c in mc.load_all()] == ["alpha", "beta", "gamma"]


def test_get_one_returns_none_for_unknown(isolated: Path) -> None:
    config = _stdio()
    config.validate()
    mc.save_all([config])
    assert mc.get_one("tavily") is not None
    assert mc.get_one("brave") is None


def test_delete_reports_whether_it_deleted_anything(isolated: Path) -> None:
    config = _stdio()
    config.validate()
    mc.save_all([config])
    assert mc.delete("tavily") is True
    assert mc.delete("tavily") is False
    assert mc.load_all() == []


def test_enabled_servers_filters_in_file_order(isolated: Path) -> None:
    on_one = _stdio(id="one")
    on_one.validate()
    off = _stdio(id="off", enabled=False)
    off.validate()
    on_two = _stdio(id="two")
    on_two.validate()
    mc.save_all([on_one, off, on_two])
    assert [c.id for c in mc.enabled_servers()] == ["one", "two"]


def test_servers_path_lives_under_the_data_dir(isolated: Path) -> None:
    assert mc.servers_path() == isolated / "mcp-servers.json"


# ---------------------------------------------------------------------------
# 7) 上限与兜底分支
#
# 这些分支平时不会走到，但每一条都对应一个「手滑粘贴」或「配置文件被写坏」的
# 真实场景。不测的话它们就只是看起来像防护的代码：真出问题时才发现 raise 写错
# 了类型、或者异常被吞掉了。
# ---------------------------------------------------------------------------


def test_servers_path_really_uses_the_data_dir() -> None:
    """`servers_path()` 的真身（非 monkeypatch 版）。

    其他用例都把 `mc.servers_path` 换掉了，所以这个函数体本身从来没被执行过 ——
    如果它哪天写错成 `app_data_dir() / "mcp.json"`，测试会全绿而用户的配置读写
    全部指向另一个文件。
    """
    from lab.paths import app_data_dir

    assert _REAL_SERVERS_PATH() == app_data_dir() / "mcp-servers.json"


def test_a_too_long_command_is_rejected() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _stdio(command="n" * (mc.MAX_STRING_LEN + 1)).validate()
    assert "command 过长" in excinfo.value.message


def test_a_url_with_a_space_is_rejected() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _http(url="https://mcp.example.com/my server").validate()
    assert "url 不合法" in excinfo.value.message


def test_a_too_long_url_is_rejected() -> None:
    with pytest.raises(ConfigError):
        _http(url="https://mcp.example.com/" + "a" * mc.MAX_STRING_LEN).validate()


def test_too_many_args_is_rejected() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _stdio(args=["-y"] * (mc.MAX_ARGS + 1)).validate()
    assert "参数数量过多" in excinfo.value.message


def test_a_too_long_arg_is_rejected() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _stdio(args=["a" * (mc.MAX_STRING_LEN + 1)]).validate()
    assert "单个参数过长" in excinfo.value.message


def test_env_must_be_an_object() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _stdio(env=["TAVILY_API_KEY=xxx"]).validate()
    assert "env 必须是" in excinfo.value.message


def test_too_many_env_vars_is_rejected() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _stdio(env={f"KEY_{i}": "x" for i in range(mc.MAX_ENV_VARS + 1)}).validate()
    assert "环境变量过多" in excinfo.value.message


def test_a_too_long_env_value_is_rejected() -> None:
    with pytest.raises(ConfigError) as excinfo:
        _stdio(env={"KEY": "x" * (mc.MAX_STRING_LEN + 1)}).validate()
    assert "的值过长" in excinfo.value.message


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, True),
        (True, True),
        (False, False),
        ("true", True),
        ("TRUE", True),
        ("1", True),
        ("yes", True),
        ("false", False),
        ("False", False),
        ("0", False),
        ("no", False),
        ("  true  ", True),
    ],
)
def test_enabled_parsing(raw: object, expected: bool) -> None:
    """手写 JSON 时 `"enabled": "true"` 很常见，能无歧义读懂就接受。"""
    assert mc._coerce_bool(raw, True) == (expected, None)


def test_created_at_rejects_a_boolean() -> None:
    """`"created_at": true` 走 int(True) 会得到 1 —— 看着像时间戳，其实是笔误。"""
    value, problem = mc._coerce_created_at(True)
    assert value == 0
    assert problem is not None
    assert "created_at 必须是整数" in problem


def test_created_at_rejects_a_non_numeric_type() -> None:
    value, problem = mc._coerce_created_at(["2026-01-01"])
    assert value == 0
    assert problem is not None


def test_created_at_accepts_a_numeric_string() -> None:
    assert mc._coerce_created_at("1794504267") == (1794504267, None)


def test_a_record_without_an_id_is_skipped(isolated: Path) -> None:
    _write(isolated, {"version": 1, "servers": [{"transport": "stdio", "command": "npx"}]})
    configs, problems = mc.load_with_problems()
    assert configs == []
    assert "缺少 id" in problems[0]


def test_an_unreadable_file_reports_the_os_error(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """权限不足 / 是个目录 / 磁盘坏了：不能假装「没有配置」。"""
    _write(isolated, {"version": 1, "servers": []})

    def boom(self: Path, *args: object, **kwargs: object) -> str:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_text", boom)
    configs, problems = mc.load_with_problems()
    assert configs == []
    assert len(problems) == 1
    assert "读不了" in problems[0]
    assert "PermissionError" in problems[0]


def test_chmod_failure_does_not_break_saving(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows / 挂载盘不支持 POSIX 权限位，写盘必须照常成功。"""

    def boom(*args: object, **kwargs: object) -> None:
        raise OSError("chmod is not supported here")

    monkeypatch.setattr(mc.os, "chmod", boom)
    config = _stdio()
    config.validate()
    mc.save_all([config])
    assert [c.id for c in mc.load_all()] == ["tavily"]

"""W6.5 二期：`/admin/providers` 与 `/v1/models` 的 HTTP 契约。

这份文件的立场是「用户会在界面上做什么」，每一条都对应一个真实误操作或事故：

- 新建时密钥填了，`GET` 回来**不能有明文** —— 这是「只写不读」的验收点；
- 编辑时密钥留空**不能把原密钥冲掉** —— 这是最容易写错的一条（PATCH 语义）；
- 重名必须 409 而不是静默覆盖 —— `store.upsert` 遇同 id 是整体替换，
  放过去就会把另一个 provider 的密钥覆盖掉；
- 写完必须让 `get_client` 缓存失效 —— 否则「界面里新建了 provider，
  聊天还说未知模型」，只能重启进程；
- `models:discover` 失败要返回结构化 `error`，不是 500 —— 密钥填错是用户输入问题。

隔离：`store.providers_path` 被换到 `tmp_path`，所以不会碰仓库里的 `data/`。
`require_token` 在 `API_TOKEN` 未配置时直接放行（conftest 里也没配），
所以这里不需要带 token；鉴权本身由 `tests/api/test_api_auth.py` 负责。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from lab import audit
from lab.api.deps import get_client
from lab.api.main import create_app
from lab.providers import store

_BASE_PAYLOAD: dict[str, Any] = {
    "id": "acme",
    "label": "Acme 网关",
    "base_url": "https://gateway.example/v1",
    "protocol": "openai-chat",
    "api_key": "sk-acme-1234567890",
    "models": ["gpt-4o-mini"],
}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    target = tmp_path / "data" / "providers.json"
    monkeypatch.setattr(store, "providers_path", lambda: target)
    # 审计同样隔离：写操作现在会落 config.change，不能让这些行写进
    # 会话级共享的临时库里（那会让「本轮新增了几条」这类断言互相干扰）。
    monkeypatch.setattr(audit, "database_path", lambda: tmp_path / "data" / "audit.sqlite3")
    # 每个用例前后都清一次：`get_client` 是进程级 lru_cache，
    # 不清会让「写操作后缓存失效」这条断言失去意义（它本来就已失效）。
    get_client.cache_clear()
    yield TestClient(create_app())
    get_client.cache_clear()


def _create(client: TestClient, **overrides: Any) -> dict[str, Any]:
    payload = dict(_BASE_PAYLOAD)
    payload.update(overrides)
    response = client.post("/admin/providers", json=payload)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()["provider"]
    return created


# --------------------------------------------------------------------------
# 列表 / 新建
# --------------------------------------------------------------------------


def test_list_is_empty_initially(client: TestClient) -> None:
    body = client.get("/admin/providers").json()

    assert body["providers"] == []
    # 前端拿这三个字段就地校验，不用把规则复制一份到 TS 里
    assert body["reserved_ids"] == ["mock"]
    assert body["protocols"] == ["anthropic-messages", "openai-chat"]
    assert body["max_models"] == store.MAX_MODELS


def test_create_then_list_hides_the_key(client: TestClient) -> None:
    created = _create(client)

    listed = client.get("/admin/providers").json()["providers"]

    assert [p["id"] for p in listed] == ["acme"]
    for provider in (created, listed[0]):
        assert "api_key" not in provider
        assert provider["has_key"] is True
        assert provider["key_hint"] == "…7890"
        assert "1234567890" not in json.dumps(provider)


def test_create_persists_to_the_json_file(client: TestClient) -> None:
    _create(client)

    raw = json.loads(store.providers_path().read_text(encoding="utf-8"))

    assert raw["version"] == 1
    assert raw["providers"][0]["id"] == "acme"
    # 落盘那一份**必须**有密钥（密文），否则重启后就用不了了
    stored = raw["providers"][0]["api_key"]
    assert stored.startswith("v1:")
    assert "sk-acme-1234567890" not in stored


def test_create_duplicate_is_409(client: TestClient) -> None:
    _create(client)

    response = client.post("/admin/providers", json=_BASE_PAYLOAD)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "provider_conflict"


def test_create_with_reserved_id_is_422(client: TestClient) -> None:
    """占用内置名会让「请求到底发到哪台服务器」变得有歧义，必须在写入口就拒。"""
    response = client.post("/admin/providers", json={**_BASE_PAYLOAD, "id": "mock"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_provider"
    assert store.load_all() == []


def test_create_with_bad_url_is_422(client: TestClient) -> None:
    response = client.post(
        "/admin/providers", json={**_BASE_PAYLOAD, "base_url": "gateway.example/v1"}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_provider"


def test_create_bad_id_is_422_before_conflict_check(client: TestClient) -> None:
    """id 格式错时报「格式不对」比报「已存在」有用。"""
    _create(client)

    response = client.post("/admin/providers", json={**_BASE_PAYLOAD, "id": "Bad Id"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_provider"


# --------------------------------------------------------------------------
# PATCH：留空 = 不改（只写不读的唯一可行解）
# --------------------------------------------------------------------------


def test_patch_label_keeps_existing_key(client: TestClient) -> None:
    _create(client)

    response = client.patch("/admin/providers/acme", json={"label": "改了名字"})

    assert response.status_code == 200
    assert response.json()["provider"]["label"] == "改了名字"
    # 关键断言：没有 api_key 字段传进来，原密钥必须还在
    assert store.get_one("acme") is not None
    assert store.get_one("acme").api_key == "sk-acme-1234567890"  # type: ignore[union-attr]


def test_patch_empty_string_key_also_keeps_it(client: TestClient) -> None:
    """界面把「没填」提交成空串是常态，不能因此把密钥清掉。"""
    _create(client)

    response = client.patch("/admin/providers/acme", json={"api_key": ""})

    assert response.status_code == 200
    assert store.get_one("acme").api_key == "sk-acme-1234567890"  # type: ignore[union-attr]


def test_patch_new_key_replaces_it(client: TestClient) -> None:
    _create(client)

    response = client.patch("/admin/providers/acme", json={"api_key": "sk-new-99998888"})

    assert response.status_code == 200
    assert response.json()["provider"]["key_hint"] == "…8888"
    assert store.get_one("acme").api_key == "sk-new-99998888"  # type: ignore[union-attr]


def test_patch_keeps_created_at(client: TestClient) -> None:
    created = _create(client)

    updated = client.patch("/admin/providers/acme", json={"label": "x"}).json()["provider"]

    assert updated["created_at"] == created["created_at"]


def test_patch_missing_provider_is_404(client: TestClient) -> None:
    response = client.patch("/admin/providers/nope", json={"label": "x"})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "provider_not_found"


def test_patch_invalid_url_is_422_and_leaves_file_untouched(client: TestClient) -> None:
    _create(client)
    before = store.providers_path().read_text(encoding="utf-8")

    response = client.patch("/admin/providers/acme", json={"base_url": "nope"})

    assert response.status_code == 422
    assert store.providers_path().read_text(encoding="utf-8") == before


# --------------------------------------------------------------------------
# DELETE
# --------------------------------------------------------------------------


def test_delete_removes_provider(client: TestClient) -> None:
    _create(client)

    response = client.delete("/admin/providers/acme")

    assert response.status_code == 200
    assert response.json() == {"deleted": "acme"}
    assert store.load_all() == []


def test_delete_missing_is_404(client: TestClient) -> None:
    response = client.delete("/admin/providers/nope")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "provider_not_found"


# --------------------------------------------------------------------------
# 缓存失效：不失效的表现是「界面新建了 provider，聊天还说未知模型」
# --------------------------------------------------------------------------


def test_create_invalidates_client_cache(client: TestClient) -> None:
    first = get_client()
    _create(client)

    assert get_client() is not first


def test_patch_invalidates_client_cache(client: TestClient) -> None:
    _create(client)
    before = get_client()

    client.patch("/admin/providers/acme", json={"models": ["gpt-4o"]})

    assert get_client() is not before


def test_delete_invalidates_client_cache(client: TestClient) -> None:
    _create(client)
    before = get_client()

    client.delete("/admin/providers/acme")

    assert get_client() is not before


# --------------------------------------------------------------------------
# /v1/models：对话页选择器的数据源
# --------------------------------------------------------------------------


def test_models_is_empty_before_any_provider(client: TestClient) -> None:
    """W12：模型只来自 providers.json，所以一个 provider 都没配时必须返回空列表。

    这是前端的空态入口：空列表 + 409 = 「去设置页添加一个 API」，而不是报错。
    """
    assert client.get("/v1/models").json()["data"] == []


def test_models_lists_custom_models_in_file_order(client: TestClient) -> None:
    """顺序就是文件顺序，也就是「第一个模型即默认模型」的依据。"""
    _create(client, models=["gpt-4o-mini", "gpt-4o"])

    ids = [entry["id"] for entry in client.get("/v1/models").json()["data"]]

    assert ids == ["acme/gpt-4o-mini", "acme/gpt-4o"]


def test_models_marks_models_with_a_known_public_price(client: TestClient) -> None:
    """provider id 是用户自起的，价格表按模型名收录 —— `acme/gpt-4o-mini` 也要判有价，
    否则同一张表换个 provider id 就全变「未收录价格」。"""
    _create(client)

    entry = client.get("/v1/models").json()["data"][0]

    assert entry["priced"] is True


def test_models_marks_truly_unknown_models_as_unpriced(client: TestClient) -> None:
    """价格表里彻底没有的模型，UI 要显示「未知」而不是 $0.000000。"""
    _create(client, models=["mystery-model-v9"])

    entry = client.get("/v1/models").json()["data"][0]

    assert entry["priced"] is False


# --------------------------------------------------------------------------
# models:discover：代理上游，失败返回结构化 error 而不是 500
# --------------------------------------------------------------------------


@respx.mock
def test_discover_returns_upstream_models(client: TestClient) -> None:
    _create(client)
    route = respx.get("https://gateway.example/v1/models").mock(
        return_value=httpx.Response(
            200,
            json={"data": [{"id": "gpt-4o-mini"}, {"id": "gpt-4o"}, {"id": "o3"}]},
        )
    )

    response = client.post("/admin/providers/acme/models:discover")

    assert response.status_code == 200
    assert response.json() == {"models": ["gpt-4o-mini", "gpt-4o", "o3"], "error": None}
    # 必须真的带上了密钥去问；否则自建中转站全部 401
    assert route.calls[0].request.headers["Authorization"] == "Bearer sk-acme-1234567890"


@respx.mock
def test_discover_sends_placeholder_when_no_key(client: TestClient) -> None:
    """LM Studio / vLLM 不校验密钥，但不少网关是「必须有这个头、内容不看」。"""
    _create(client, id="local", api_key="", models=[])
    route = respx.get("https://gateway.example/v1/models").mock(
        return_value=httpx.Response(200, json={"data": [{"id": "qwen"}]})
    )

    client.post("/admin/providers/local/models:discover")

    assert route.calls[0].request.headers["Authorization"] == "Bearer not-required"


@respx.mock
def test_discover_upstream_error_returns_error_field(client: TestClient) -> None:
    _create(client)
    respx.get("https://gateway.example/v1/models").mock(return_value=httpx.Response(500))

    body = client.post("/admin/providers/acme/models:discover").json()

    assert body["models"] == []
    assert body["error"] == "上游返回 500"


@respx.mock
def test_discover_connection_error_is_reported_not_raised(client: TestClient) -> None:
    _create(client)
    respx.get("https://gateway.example/v1/models").mock(side_effect=httpx.ConnectError("nope"))

    body = client.post("/admin/providers/acme/models:discover").json()

    assert body["models"] == []
    assert body["error"] is not None
    assert "连不上该地址" in body["error"]


@respx.mock
def test_discover_non_json_is_reported(client: TestClient) -> None:
    _create(client)
    respx.get("https://gateway.example/v1/models").mock(
        return_value=httpx.Response(200, text="<html>502 Bad Gateway</html>")
    )

    body = client.post("/admin/providers/acme/models:discover").json()

    assert body["error"] == "上游返回的不是 JSON"


@respx.mock
def test_discover_missing_data_array_is_reported(client: TestClient) -> None:
    _create(client)
    respx.get("https://gateway.example/v1/models").mock(
        return_value=httpx.Response(200, json={"object": "list"})
    )

    body = client.post("/admin/providers/acme/models:discover").json()

    assert body["error"] == "上游 /models 响应里没有 data 数组"


@respx.mock
def test_discover_truncates_to_max_models(client: TestClient) -> None:
    """防手滑：上游有几千个模型时不能把整份塞进前端。"""
    _create(client)
    huge = {"data": [{"id": f"m{i}"} for i in range(store.MAX_MODELS + 50)]}
    respx.get("https://gateway.example/v1/models").mock(return_value=httpx.Response(200, json=huge))

    body = client.post("/admin/providers/acme/models:discover").json()

    assert len(body["models"]) == store.MAX_MODELS


def test_discover_missing_provider_is_404(client: TestClient) -> None:
    response = client.post("/admin/providers/nope/models:discover")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "provider_not_found"


# --------------------------------------------------------------------------
# J1：写操作必须落 config.change 审计（只记字段名与「密钥是否设置」，不记值）
# --------------------------------------------------------------------------


def _config_changes(client: TestClient, target: str) -> list[dict[str, Any]]:
    """取某个 target 的全部 config.change 事件（新的在前）。"""
    body = client.get(
        "/admin/audit",
        params={"action": "config.change", "target": target, "limit": 50},
    ).json()
    events: list[dict[str, Any]] = body["events"]
    return events


def test_create_records_config_change_without_values(client: TestClient) -> None:
    _create(client)

    events = _config_changes(client, "acme")

    assert len(events) == 1
    event = events[0]
    assert event["action"] == "config.change"
    assert event["outcome"] == "ok"
    assert "新建渠道 acme" in event["detail"]
    # 字段名可见，顺序稳定（排序后），便于人读也便于断言
    assert event["data"]["fields"] == ["api_key", "base_url", "id", "label", "models", "protocol"]
    assert event["data"]["api_key"] == "set"
    # 红线：审计里绝不出现密钥明文，也不出现任何字段值
    dumped = json.dumps(event, ensure_ascii=False)
    assert "sk-acme-1234567890" not in dumped
    assert "gateway.example" not in dumped
    assert "Acme 网关" not in dumped


def test_create_without_key_says_so(client: TestClient) -> None:
    _create(client, api_key="")

    (event,) = _config_changes(client, "acme")

    assert event["data"]["api_key"] == "unchanged"
    assert "未设置密钥" in event["detail"]


def test_update_records_only_the_touched_fields(client: TestClient) -> None:
    _create(client)

    patched = client.patch("/admin/providers/acme", json={"label": "改名了"})
    assert patched.status_code == 200

    # 新的在前
    events = _config_changes(client, "acme")
    assert len(events) == 2
    latest, created = events
    assert "修改渠道 acme" in latest["detail"]
    assert latest["data"]["fields"] == ["label"]
    # 没传 api_key 就不该声称换了密钥
    assert latest["data"]["api_key"] == "unchanged"
    assert created["data"]["fields"][0] == "api_key"  # 新建那条还在

    # 传了密钥才记 set
    with_key = client.patch("/admin/providers/acme", json={"api_key": "sk-new-key-abcdef"})
    assert with_key.status_code == 200
    latest = _config_changes(client, "acme")[0]
    assert latest["data"]["api_key"] == "set"
    assert latest["data"]["fields"] == ["api_key"]
    assert "sk-new-key-abcdef" not in json.dumps(latest, ensure_ascii=False)


def test_delete_records_config_change(client: TestClient) -> None:
    _create(client, models=["gpt-4o-mini", "gpt-4o"])

    assert client.delete("/admin/providers/acme").status_code == 200

    latest = _config_changes(client, "acme")[0]
    assert "删除渠道 acme" in latest["detail"]
    assert "2 个模型" in latest["detail"]
    assert latest["data"]["fields"] == []


def test_rejected_writes_do_not_record_audit(client: TestClient) -> None:
    _create(client)
    before = len(_config_changes(client, "acme"))

    # 409：重名
    duplicate = client.post("/admin/providers", json=_BASE_PAYLOAD)
    assert duplicate.status_code == 409
    # 404：改一个不存在
    missing = client.patch("/admin/providers/nope", json={"label": "x"})
    assert missing.status_code == 404
    # 422：地址不合法
    invalid = client.post(
        "/admin/providers", json=dict(_BASE_PAYLOAD, id="bad", base_url="not-a-url")
    )
    assert invalid.status_code == 422

    assert len(_config_changes(client, "acme")) == before


# ---------- 渠道展示顺序（W12-C2）----------


def _create_provider(client: TestClient, provider_id: str, model: str) -> None:
    response = client.post(
        "/admin/providers",
        json={**_BASE_PAYLOAD, "id": provider_id, "label": provider_id, "models": [model]},
    )
    assert response.status_code == 201


def test_reorder_changes_list_and_models_order(client: TestClient) -> None:
    """顺序只在 `providers.json` 存一份：渠道清单与 `/v1/models` 一起变。"""
    _create_provider(client, "acme", "gpt-4o-mini")
    _create_provider(client, "beta", "claude-3-5-haiku")

    response = client.put("/admin/providers/order", json={"ids": ["beta", "acme"]})

    assert response.status_code == 200
    assert [p["id"] for p in response.json()["providers"]] == ["beta", "acme"]
    listed = client.get("/admin/providers").json()["providers"]
    assert [p["id"] for p in listed] == ["beta", "acme"]
    models = client.get("/v1/models").json()["data"]
    assert [row["id"] for row in models] == ["beta/claude-3-5-haiku", "acme/gpt-4o-mini"]


def test_reorder_rejects_bad_sets_without_touching_order(client: TestClient) -> None:
    """缺、多、重都必须 422（invalid_provider），而且不能把现有顺序改坏。"""
    _create_provider(client, "acme", "gpt-4o-mini")
    _create_provider(client, "beta", "claude-3-5-haiku")

    for ids in (["acme"], ["acme", "gamma"], ["acme", "acme"]):
        response = client.put("/admin/providers/order", json={"ids": ids})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_provider"

    listed = client.get("/admin/providers").json()["providers"]
    assert [p["id"] for p in listed] == ["acme", "beta"]


def test_reorder_records_audit(client: TestClient) -> None:
    """J1 的延续：顺序变化也是一次配置变更，要能在审计里查回来。"""
    _create_provider(client, "acme", "gpt-4o-mini")
    _create_provider(client, "beta", "claude-3-5-haiku")

    client.put("/admin/providers/order", json={"ids": ["beta", "acme"]})

    changes = _config_changes(client, "providers-order")
    assert changes
    assert changes[0]["data"]["order"] == ["beta", "acme"]

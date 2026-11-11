"""W6.5 补 3：对话页落库接口的 HTTP 契约。

分层理由：`chat/store.py` 的 SQL 形状由 `tests/unit/test_chat_store.py` 逐条断言，
`chat/routes.py` 自己那点逻辑 —— 参数校验、空消息过滤、预览挑哪条、404 怎么抛、
事务在哪儿提交 —— 在这里测。把两者混在一起写就得造一个能执行真实 SQL 的假
session（`JSONB` / `gen_random_uuid()` / `BigInteger autoincrement` 都不是 SQLite
认的东西），成本比被测代码还高，而且测出来的东西和线上不是同一个。

所以替身是「内存里的 store 函数」而不是「假的 AsyncSession」：这一层只关心
「路由交给 store 的东西对不对」「store 说什么，路由就回什么」。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab.api.main import create_app
from lab.api.rag_deps import get_rag_session
from lab.chat import store

_CID = uuid.UUID("11111111-2222-3333-4444-555555555555")
_NOW = datetime(2026, 11, 11, 12, 0, 0, tzinfo=UTC)


class _Row:
    """同时扮演 `ChatConversation` 与 `ChatMessage`：路由只按属性读。

    属性先声明注解再 `setattr`，而不是 `self.__dict__.update(kwargs)` ——
    本仓 mypy 开着 `disallow_untyped_defs`，动态塞进去的属性它一律看不见，
    于是「路由读了 row.title」会被判成 attr-defined 错误。
    """

    id: Any
    title: str
    model: str | None
    role: str
    content: str
    meta: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime

    def __init__(self, **kwargs: Any) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)


class _FakeSession:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


class _FakeStore:
    """内存版 store。行为对齐真实实现的对外契约，不模拟 SQL。"""

    def __init__(self) -> None:
        self.conversations: dict[uuid.UUID, _Row] = {}
        self.messages: dict[uuid.UUID, list[_Row]] = {}
        self.saved: list[dict[str, Any]] = []
        self.next_message_id = 1

    # --- 读 ---
    async def list_conversations(self, session: Any, *, limit: int = 100) -> list[dict[str, Any]]:
        rows = [
            {
                "id": row.id,
                "title": row.title,
                "model": row.model,
                "message_count": len(self.messages.get(row.id, [])),
                "preview": store._preview_of(
                    self.messages[row.id][-1].content if self.messages.get(row.id) else ""
                ),
                "created_at": row.created_at,
                "updated_at": row.updated_at,
            }
            for row in sorted(self.conversations.values(), key=lambda r: r.updated_at, reverse=True)
        ]
        return rows[:limit]

    async def summary_of(self, session: Any, conversation_id: uuid.UUID) -> dict[str, Any] | None:
        row = self.conversations.get(conversation_id)
        if row is None:
            return None
        messages = self.messages.get(conversation_id, [])
        return {
            "id": row.id,
            "title": row.title,
            "model": row.model,
            "message_count": len(messages),
            "preview": store._preview_of(messages[-1].content if messages else ""),
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    async def get_conversation(
        self, session: Any, conversation_id: uuid.UUID
    ) -> tuple[_Row, list[_Row]] | None:
        row = self.conversations.get(conversation_id)
        if row is None:
            return None
        return row, list(self.messages.get(conversation_id, []))

    # --- 写 ---
    async def save_conversation(
        self,
        session: Any,
        conversation_id: uuid.UUID,
        *,
        title: str,
        model: str | None,
        messages: list[dict[str, Any]],
    ) -> _Row:
        self.saved.append(
            {"id": conversation_id, "title": title, "model": model, "messages": messages}
        )
        existing = self.conversations.get(conversation_id)
        row = _Row(
            id=conversation_id,
            title=title,
            model=model,
            created_at=existing.created_at if existing else _NOW,
            updated_at=_NOW,
        )
        self.conversations[conversation_id] = row
        built: list[_Row] = []
        for item in messages:
            built.append(
                _Row(
                    id=self.next_message_id,
                    role=item["role"],
                    content=item["content"],
                    meta=item.get("meta"),
                )
            )
            self.next_message_id += 1
        self.messages[conversation_id] = built
        return row

    async def rename_conversation(
        self, session: Any, conversation_id: uuid.UUID, *, title: str
    ) -> _Row | None:
        row = self.conversations.get(conversation_id)
        if row is None:
            return None
        row.title = title
        row.updated_at = _NOW
        return row

    async def delete_conversation(self, session: Any, conversation_id: uuid.UUID) -> bool:
        if conversation_id not in self.conversations:
            return False
        del self.conversations[conversation_id]
        self.messages.pop(conversation_id, None)
        return True


class _Harness:
    def __init__(self) -> None:
        self.fake = _FakeStore()
        self.session = _FakeSession()
        self.app = create_app()

        async def _session() -> AsyncIterator[_FakeSession]:
            yield self.session

        self.app.dependency_overrides[get_rag_session] = _session
        self.client = TestClient(self.app)

    def saved_messages(self) -> list[dict[str, Any]]:
        return self.fake.saved[-1]["messages"] if self.fake.saved else []


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Harness]:
    """把 store 的六个入口换成内存实现；用例结束还原，避免污染别的模块。"""
    made = _Harness()
    for name in (
        "list_conversations",
        "summary_of",
        "get_conversation",
        "save_conversation",
        "rename_conversation",
        "delete_conversation",
    ):
        monkeypatch.setattr(store, name, getattr(made.fake, name), raising=True)
    yield made


def _save_body(
    *, title: str = "关于货币政策", messages: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "title": title,
        "model": "deepseek/deepseek-flash",
        "messages": messages
        if messages is not None
        else [
            {"role": "user", "content": "央行最近做了什么"},
            {"role": "assistant", "content": "公开市场操作投放流动性"},
        ],
    }


# ---------------- 保存 ----------------


def test_save_creates_conversation_and_returns_summary(harness: _Harness) -> None:
    response = harness.client.put(f"/v1/chat/conversations/{_CID}", json=_save_body())

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(_CID)
    assert body["title"] == "关于货币政策"
    assert body["message_count"] == 2
    # 预览取最后一条非空消息
    assert body["preview"] == "公开市场操作投放流动性"
    assert harness.session.commits == 1


def test_save_is_idempotent_for_same_id(harness: _Harness) -> None:
    first = harness.client.put(f"/v1/chat/conversations/{_CID}", json=_save_body(title="第一次"))
    second = harness.client.put(f"/v1/chat/conversations/{_CID}", json=_save_body(title="第二次"))

    assert first.status_code == second.status_code == 200
    assert second.json()["title"] == "第二次"
    # 全量覆盖：两次都只有两条，不是累加成四条
    assert second.json()["message_count"] == 2
    listed = harness.client.get("/v1/chat/conversations").json()["conversations"]
    assert len(listed) == 1


def test_save_drops_blank_message_without_meta(harness: _Harness) -> None:
    # 纯空白且无 meta 的消息没有任何信息量，存下来侧栏预览就是一片空白
    body = _save_body(
        messages=[
            {"role": "user", "content": "问"},
            {"role": "assistant", "content": "   "},
            {"role": "assistant", "content": "\n\t"},
        ]
    )

    response = harness.client.put(f"/v1/chat/conversations/{_CID}", json=body)

    assert response.status_code == 200
    assert response.json()["message_count"] == 1
    assert [m["content"] for m in harness.saved_messages()] == ["问"]


def test_save_keeps_empty_content_message_when_it_has_meta(harness: _Harness) -> None:
    # 「中止时的那半句」正文可能是空串但带 interrupted 标记 ——
    # 存下来才有「这里断过」的位置信息，丢了前端会把中断位置记错
    body = _save_body(
        messages=[
            {"role": "user", "content": "讲个长故事"},
            {"role": "assistant", "content": "", "meta": {"incomplete": True}},
        ]
    )

    response = harness.client.put(f"/v1/chat/conversations/{_CID}", json=body)

    assert response.json()["message_count"] == 2
    kept = harness.saved_messages()
    assert kept[1] == {"role": "assistant", "content": "", "meta": {"incomplete": True}}


def test_save_keeps_partial_text_with_meta(harness: _Harness) -> None:
    # 更常见的情况：收了几个字就被中止。正文非空 + meta 有标记，两者都留
    body = _save_body(
        messages=[
            {"role": "user", "content": "数数"},
            {"role": "assistant", "content": "一、二、", "meta": {"incomplete": True}},
        ]
    )

    harness.client.put(f"/v1/chat/conversations/{_CID}", json=body)

    assert harness.saved_messages()[1]["meta"] == {"incomplete": True}


def test_save_rejects_empty_messages_list(harness: _Harness) -> None:
    # 空会话本身合法（点了「新建对话」还没说话就刷新），这里断言的是
    # 「允许存但没有内容」，而不是 422 —— 前端会因为 422 弹一个不必要的错误
    response = harness.client.put(
        f"/v1/chat/conversations/{_CID}", json={"title": "", "model": None, "messages": []}
    )

    assert response.status_code == 200
    assert response.json()["message_count"] == 0


def test_save_rejects_unknown_role(harness: _Harness) -> None:
    body = _save_body(messages=[{"role": "system", "content": "你是助手"}])

    response = harness.client.put(f"/v1/chat/conversations/{_CID}", json=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_save_rejects_unknown_extra_field(harness: _Harness) -> None:
    # extra="forbid"：拼错的字段名要报错，而不是被静默丢掉
    body = _save_body()
    body["extra_field"] = 1

    response = harness.client.put(f"/v1/chat/conversations/{_CID}", json=body)

    assert response.status_code == 422


def test_save_rejects_overlong_title(harness: _Harness) -> None:
    body = _save_body(title="标" * 121)

    response = harness.client.put(f"/v1/chat/conversations/{_CID}", json=body)

    assert response.status_code == 422


def test_save_rejects_too_many_messages(harness: _Harness) -> None:
    body = _save_body(messages=[{"role": "user", "content": "问"}] * 401)

    response = harness.client.put(f"/v1/chat/conversations/{_CID}", json=body)

    assert response.status_code == 422


def test_save_strips_title(harness: _Harness) -> None:
    harness.client.put(f"/v1/chat/conversations/{_CID}", json=_save_body(title="  带空格  "))

    assert harness.fake.saved[-1]["title"] == "带空格"


def test_save_rejects_non_uuid_path(harness: _Harness) -> None:
    response = harness.client.put("/v1/chat/conversations/not-a-uuid", json=_save_body())

    assert response.status_code == 422


# ---------------- 列表 / 读全文 ----------------


def test_list_is_empty_initially(harness: _Harness) -> None:
    response = harness.client.get("/v1/chat/conversations")

    assert response.status_code == 200
    assert response.json() == {"conversations": []}


def test_list_returns_summaries_not_content(harness: _Harness) -> None:
    harness.client.put(f"/v1/chat/conversations/{_CID}", json=_save_body())

    listed = harness.client.get("/v1/chat/conversations").json()["conversations"]

    assert len(listed) == 1
    assert listed[0]["preview"] == "公开市场操作投放流动性"
    # 列表是侧栏用的，不该把每条消息都搬给前端
    assert "messages" not in listed[0]


def test_list_rejects_limit_out_of_range(harness: _Harness) -> None:
    assert harness.client.get("/v1/chat/conversations?limit=0").status_code == 422
    assert harness.client.get("/v1/chat/conversations?limit=501").status_code == 422


def test_get_returns_messages_in_order(harness: _Harness) -> None:
    harness.client.put(f"/v1/chat/conversations/{_CID}", json=_save_body())

    response = harness.client.get(f"/v1/chat/conversations/{_CID}")

    assert response.status_code == 200
    body = response.json()
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    assert body["messages"][1]["content"] == "公开市场操作投放流动性"
    assert body["messages"][0]["id"] < body["messages"][1]["id"]


def test_get_missing_conversation_is_404(harness: _Harness) -> None:
    response = harness.client.get(f"/v1/chat/conversations/{uuid.uuid4()}")

    assert response.status_code == 404
    # 500 会让前端当成服务故障去重试；404 才是「这条没了」
    assert response.json()["error"]["code"] == "conversation_not_found"


# ---------------- 重命名 ----------------


def test_rename_updates_title(harness: _Harness) -> None:
    harness.client.put(f"/v1/chat/conversations/{_CID}", json=_save_body(title="旧标题"))

    response = harness.client.patch(f"/v1/chat/conversations/{_CID}", json={"title": "新标题"})

    assert response.status_code == 200
    assert response.json()["title"] == "新标题"


def test_rename_does_not_touch_messages(harness: _Harness) -> None:
    harness.client.put(f"/v1/chat/conversations/{_CID}", json=_save_body())
    harness.client.patch(f"/v1/chat/conversations/{_CID}", json={"title": "改名后"})

    detail = harness.client.get(f"/v1/chat/conversations/{_CID}").json()

    assert detail["title"] == "改名后"
    assert len(detail["messages"]) == 2


def test_rename_returns_summary_with_count(harness: _Harness) -> None:
    # PATCH 的返回值要和列表里那一行同形，否则前端改名后条数会跳成 0
    harness.client.put(f"/v1/chat/conversations/{_CID}", json=_save_body())

    body = harness.client.patch(f"/v1/chat/conversations/{_CID}", json={"title": "新"}).json()

    assert body["message_count"] == 2
    assert body["preview"] == "公开市场操作投放流动性"


def test_rename_missing_is_404(harness: _Harness) -> None:
    response = harness.client.patch(f"/v1/chat/conversations/{uuid.uuid4()}", json={"title": "x"})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "conversation_not_found"


def test_rename_rejects_empty_title(harness: _Harness) -> None:
    harness.client.put(f"/v1/chat/conversations/{_CID}", json=_save_body())

    response = harness.client.patch(f"/v1/chat/conversations/{_CID}", json={"title": ""})

    # 改名成空串等于「没有标题」，侧栏那一行就认不出来了
    assert response.status_code == 422


# ---------------- 删除 ----------------


def test_delete_removes_conversation(harness: _Harness) -> None:
    harness.client.put(f"/v1/chat/conversations/{_CID}", json=_save_body())

    response = harness.client.delete(f"/v1/chat/conversations/{_CID}")

    assert response.status_code == 200
    assert response.json() == {"deleted": str(_CID)}
    assert harness.client.get("/v1/chat/conversations").json() == {"conversations": []}


def test_delete_is_gone_afterwards(harness: _Harness) -> None:
    harness.client.put(f"/v1/chat/conversations/{_CID}", json=_save_body())
    harness.client.delete(f"/v1/chat/conversations/{_CID}")

    assert harness.client.get(f"/v1/chat/conversations/{_CID}").status_code == 404


def test_delete_missing_is_404(harness: _Harness) -> None:
    response = harness.client.delete(f"/v1/chat/conversations/{uuid.uuid4()}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "conversation_not_found"


# ---------------- 鉴权 ----------------


def test_conversations_require_token_when_configured(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """配了 API_TOKEN 之后，对话内容比用量数字敏感得多 —— 不能裸奔。"""
    from lab.core.config import get_settings

    monkeypatch.setenv("API_TOKEN", "s3cr3t")
    get_settings.cache_clear()
    try:
        response = harness.client.get("/v1/chat/conversations")
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "unauthorized"

        ok = harness.client.get("/v1/chat/conversations", headers={"X-API-Token": "s3cr3t"})
        assert ok.status_code == 200
    finally:
        get_settings.cache_clear()

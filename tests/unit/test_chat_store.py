"""W6.5 补 3：对话落库的读写层（假 session，不连库）。

这里测的是「发出去的 SQL 长什么样」和「ORM 对象怎么被改的」，不是数据库行为 ——
真库行为由 CI 的 `db` job 用真实 pgvector 跑迁移往返来覆盖。分成两层是因为
`check` job 没有数据库，不能为了测一列 `ORDER BY` 就让整个测试套连库。

为什么用假 session 而不是 SQLite 内存库：`chat_messages` 用了 `JSONB`、
`gen_random_uuid()` 和 `BigInteger autoincrement`，SQLite 一个都不认；换成
SQLite 就得为测试引入一套方言差异，测出来的东西和线上不是同一个。

`_Handle` 同时拿着「真对象」和「声明成 AsyncSession 的视图」：前者给断言看
（`flushes` / `added` / `statements` 是假 session 自己的账），后者传给被测函数
（签名要求 `AsyncSession`）。只 cast 一次，不要在每处调用点重复。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession

from lab.chat import store
from lab.db.models import ChatConversation, ChatMessage

_CID = uuid.UUID("11111111-2222-3333-4444-555555555555")
_NOW = datetime(2026, 11, 11, 12, 0, 0, tzinfo=UTC)


class _Scalars:
    def __init__(self, items: Sequence[Any]) -> None:
        self._items = list(items)

    def all(self) -> list[Any]:
        return list(self._items)


class _Result:
    """一次 `execute()` 的返回值。按被测代码实际用到的方法按需填。"""

    def __init__(
        self,
        *,
        rows: Sequence[Any] = (),
        one: Any = None,
        scalars: Sequence[Any] = (),
    ) -> None:
        self._rows = list(rows)
        self._one = one
        self._scalars = list(scalars)

    def all(self) -> list[Any]:
        return list(self._rows)

    def one_or_none(self) -> Any:
        return self._one

    def scalars(self) -> _Scalars:
        return _Scalars(self._scalars)


class _Session:
    """只实现 store 用到的那几个方法；其余调用会真的报错（比静默返回 None 好）。"""

    def __init__(
        self,
        *,
        get_map: dict[uuid.UUID, Any] | None = None,
        results: Sequence[_Result] = (),
    ) -> None:
        self._get_map = dict(get_map or {})
        self._results = list(results)
        self.statements: list[Any] = []
        self.params: list[dict[str, Any]] = []
        self.added: list[Any] = []
        self.deleted: list[Any] = []
        self.flushes = 0
        self.commits = 0

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _Result:
        self.statements.append(statement)
        # 咨询锁那条语句带 bind params（会话 id），留一份给断言用
        self.params.append(dict(params or {}))
        return self._results.pop(0) if self._results else _Result()

    async def get(self, model: Any, primary_key: Any) -> Any:
        assert model is ChatConversation
        return self._get_map.get(primary_key)

    def add(self, row: Any) -> None:
        self.added.append(row)

    async def delete(self, row: Any) -> None:
        self.deleted.append(row)

    async def flush(self) -> None:
        self.flushes += 1

    async def commit(self) -> None:
        self.commits += 1


class _Handle:
    """假 session 的两个视图：`raw` 供断言，`sess` 供传参。"""

    def __init__(
        self,
        *,
        get_map: dict[uuid.UUID, Any] | None = None,
        results: Sequence[_Result] = (),
    ) -> None:
        self.raw = _Session(get_map=get_map, results=results)
        self.sess: AsyncSession = cast("AsyncSession", self.raw)


def _session(
    *,
    get_map: dict[uuid.UUID, Any] | None = None,
    results: Sequence[_Result] = (),
) -> _Handle:
    return _Handle(get_map=get_map, results=results)


def _compiled(statement: Any) -> str:
    return str(statement.compile(compile_kwargs={"literal_binds": True}))


def _summary_row(
    *,
    title: str = "关于货币政策的讨论",
    model: str | None = "deepseek/deepseek-flash",
    message_count: int = 4,
    last_content: str | None = "最后一句",
) -> Any:
    return SimpleNamespace(
        id=_CID,
        title=title,
        model=model,
        message_count=message_count,
        last_content=last_content,
        created_at=_NOW,
        updated_at=_NOW,
    )


def _conversation(**kwargs: Any) -> ChatConversation:
    defaults: dict[str, Any] = {
        "id": _CID,
        "title": "",
        "model": None,
        "created_at": _NOW,
        "updated_at": _NOW,
    }
    return ChatConversation(**{**defaults, **kwargs})


# ---------------- _preview_of ----------------


def test_preview_flattens_newlines() -> None:
    # 消息里的换行会把侧栏那一行撑成多行，预览必须先压平
    assert store._preview_of("第一行\n第二行\n\n第三行") == "第一行 第二行 第三行"


def test_preview_truncates_to_limit() -> None:
    preview = store._preview_of("字" * (store.PREVIEW_CHARS + 50))

    assert len(preview) == store.PREVIEW_CHARS


def test_preview_of_blank_is_empty() -> None:
    assert store._preview_of("   \n\t  ") == ""


# ---------------- list_conversations ----------------


async def test_list_maps_rows_to_summary_shape() -> None:
    handle = _session(results=[_Result(rows=[_summary_row()])])

    rows = await store.list_conversations(handle.sess)

    assert len(rows) == 1
    assert rows[0] == {
        "id": _CID,
        "title": "关于货币政策的讨论",
        "model": "deepseek/deepseek-flash",
        "message_count": 4,
        "preview": "最后一句",
        "created_at": _NOW,
        "updated_at": _NOW,
    }


async def test_list_treats_null_count_as_zero() -> None:
    # 没有消息的会话 count 子查询返回 0，但 last_content 是 NULL；不能让
    # `message_count` 变成 None —— 前端 `.length` 会直接炸。
    handle = _session(results=[_Result(rows=[_summary_row(message_count=0, last_content=None)])])

    rows = await store.list_conversations(handle.sess)

    assert rows[0]["message_count"] == 0
    assert rows[0]["preview"] == ""


async def test_list_clamps_limit_into_range() -> None:
    # 上下界都要咬住：limit=0 不能变成「不限」，limit=99999 不能把整张表捞回来
    low = _session(results=[_Result(rows=[])])
    high = _session(results=[_Result(rows=[])])

    await store.list_conversations(low.sess, limit=0)
    await store.list_conversations(high.sess, limit=99_999)

    assert "LIMIT 1" in _compiled(low.raw.statements[0])
    assert f"LIMIT {store.MAX_LIST_LIMIT}" in _compiled(high.raw.statements[0])


async def test_list_orders_by_updated_at_desc() -> None:
    handle = _session(results=[_Result(rows=[])])

    await store.list_conversations(handle.sess)

    assert "ORDER BY chat_conversations.updated_at DESC" in _compiled(handle.raw.statements[0])


# ---------------- summary_of ----------------


async def test_summary_of_returns_none_when_missing() -> None:
    handle = _session(results=[_Result(one=None)])

    assert await store.summary_of(handle.sess, _CID) is None


async def test_summary_of_matches_list_shape() -> None:
    # 两处必须同形：PATCH 之后前端拿到的摘要要和列表里看到的一模一样，
    # 否则「保存后条数变了」会被误判成丢消息。
    handle = _session(results=[_Result(one=_summary_row())])

    summary = await store.summary_of(handle.sess, _CID)

    assert summary is not None
    assert set(summary) == {
        "id",
        "title",
        "model",
        "message_count",
        "preview",
        "created_at",
        "updated_at",
    }


# ---------------- get_conversation ----------------


async def test_get_conversation_returns_none_when_missing() -> None:
    handle = _session(get_map={})

    assert await store.get_conversation(handle.sess, _CID) is None


async def test_get_conversation_returns_messages_in_write_order() -> None:
    conversation = _conversation(title="已改名")
    message = ChatMessage(conversation_id=_CID, role="user", content="问", created_at=_NOW)
    handle = _session(
        get_map={_CID: conversation},
        results=[_Result(scalars=[message])],
    )

    found = await store.get_conversation(handle.sess, _CID)

    assert found is not None
    assert found[0] is conversation
    assert [m.content for m in found[1]] == ["问"]
    assert "ORDER BY chat_messages.id" in _compiled(handle.raw.statements[0])


# ---------------- save_conversation ----------------


async def test_save_new_conversation_adds_row_and_messages() -> None:
    handle = _session(get_map={})

    conversation = await store.save_conversation(
        handle.sess,
        _CID,
        title="新对话",
        model="deepseek/deepseek-flash",
        messages=[
            {"role": "user", "content": "问", "meta": None},
            {"role": "assistant", "content": "答", "meta": {"incomplete": False}},
        ],
    )

    assert conversation.id == _CID
    assert conversation.title == "新对话"
    # 第一条是会话本身，后两条是消息
    assert len(handle.raw.added) == 3
    assert isinstance(handle.raw.added[0], ChatConversation)
    assert [row.content for row in handle.raw.added[1:]] == ["问", "答"]
    # 新建时不该去 DELETE 一张空表；唯一的语句是串行化用的咨询锁
    assert len(handle.raw.statements) == 1
    assert "pg_advisory_xact_lock" in str(handle.raw.statements[0])
    assert handle.raw.flushes == 2
    # 事务边界在路由手里，store 只 flush
    assert handle.raw.commits == 0


async def test_save_existing_deletes_previous_messages_first() -> None:
    conversation = _conversation(title="旧标题")
    handle = _session(get_map={_CID: conversation})

    await store.save_conversation(
        handle.sess,
        _CID,
        title="新标题",
        model=None,
        messages=[{"role": "user", "content": "只有一条", "meta": None}],
    )

    # 先拿锁再删：顺序反了就白加了
    assert "pg_advisory_xact_lock" in str(handle.raw.statements[0])
    assert _compiled(handle.raw.statements[1]).startswith("DELETE FROM chat_messages")
    assert conversation.title == "新标题"
    assert conversation.model is None
    assert conversation.updated_at != _NOW
    assert [row.content for row in handle.raw.added] == ["只有一条"]


async def test_save_identical_content_keeps_updated_at() -> None:
    # 打开旧会话时前端会顺手存一次；内容没变就不该把它顶到「今天」。
    conversation = _conversation(title="同一个标题")
    existing = [
        SimpleNamespace(id=1, role="user", content="问", meta=None),
        SimpleNamespace(id=2, role="assistant", content="答", meta={"incomplete": False}),
    ]
    # 第一条 execute 是咨询锁（假 session 按顺序消费结果），第二条才是查现有消息。
    handle = _session(get_map={_CID: conversation}, results=[_Result(), _Result(scalars=existing)])

    saved = await store.save_conversation(
        handle.sess,
        _CID,
        title="同一个标题",
        model=None,
        messages=[
            {"role": "user", "content": "问", "meta": None},
            {"role": "assistant", "content": "答", "meta": {"incomplete": False}},
        ],
    )

    assert saved is conversation
    assert conversation.updated_at == _NOW
    # 没有 DELETE、也没有重新插入
    assert all("DELETE" not in str(statement) for statement in handle.raw.statements)
    assert handle.raw.added == []


async def test_save_with_no_messages_keeps_conversation() -> None:
    # 允许存一个空会话：用户点了「新建对话」还没说话就刷新了页面。
    # 这不是错误状态，只是没有内容。
    handle = _session(get_map={})

    conversation = await store.save_conversation(
        handle.sess, _CID, title="", model=None, messages=[]
    )

    assert conversation.id == _CID
    assert conversation.title == ""
    assert len(handle.raw.added) == 1


async def test_save_keeps_meta_on_empty_content_message() -> None:
    # 「中止时的那半句」正文可能是空串，但 meta 里有 interrupted 标记。
    # 存下来才有「这里断过」的位置信息；存丢了前端会把中断位置记错。
    handle = _session(get_map={})

    await store.save_conversation(
        handle.sess,
        _CID,
        title="",
        model=None,
        messages=[{"role": "assistant", "content": "", "meta": {"incomplete": True}}],
    )

    assert handle.raw.added[1].content == ""
    assert handle.raw.added[1].meta == {"incomplete": True}


# ---------------- rename_conversation ----------------


async def test_rename_returns_none_when_missing() -> None:
    handle = _session(get_map={})

    assert await store.rename_conversation(handle.sess, _CID, title="x") is None
    assert handle.raw.flushes == 0


async def test_rename_only_touches_title_and_updated_at() -> None:
    conversation = _conversation(title="旧", model="m")
    handle = _session(get_map={_CID: conversation})

    renamed = await store.rename_conversation(handle.sess, _CID, title="新")

    assert renamed is conversation
    assert conversation.title == "新"
    # 重命名不该碰模型字段
    assert conversation.model == "m"
    assert conversation.updated_at != _NOW
    # 也不该重写消息
    assert handle.raw.statements == []
    assert handle.raw.flushes == 1


# ---------------- delete_conversation ----------------


async def test_delete_returns_false_when_missing() -> None:
    handle = _session(get_map={})

    assert await store.delete_conversation(handle.sess, _CID) is False
    assert handle.raw.deleted == []


async def test_delete_removes_conversation_only() -> None:
    # 消息靠外键 CASCADE 一起没；在应用层再删一遍会漏掉孤儿行
    conversation = _conversation()
    handle = _session(get_map={_CID: conversation})

    assert await store.delete_conversation(handle.sess, _CID) is True
    assert handle.raw.deleted == [conversation]
    assert handle.raw.statements == []
    assert handle.raw.flushes == 1


async def test_save_takes_advisory_lock_on_conversation_id() -> None:
    """并发保存的串行化点。

    两条同 id 的 PUT 同时跑时，「删旧消息 + 插入新消息」必须一前一后完成，
    否则后一条的 DELETE 看不见前一条刚插入的行，两份都会留下（实测 4 条变 8 条）。
    锁按会话 id 取，所以不同会话之间仍然并行。
    """
    handle = _session(get_map={_CID: _conversation()})

    await store.save_conversation(handle.sess, _CID, title="x", model=None, messages=[])

    statement = handle.raw.statements[0]
    assert "pg_advisory_xact_lock" in str(statement)
    assert "hashtextextended" in str(statement)
    # 锁的是这个会话，不是全局一把锁
    assert handle.raw.params[0] == {"key": str(_CID)}

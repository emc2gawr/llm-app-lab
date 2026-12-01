"""待办清单：todo_write 工具的校验与渲染（无状态、不落库）。
清单整份替换（last-write-wins）；状态随工具结果的 data[todos] 回传，不做增量合并。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Final, Literal

TodoStatus = Literal["pending", "in_progress", "completed"]

#: 一份清单最多几项。超了说明模型在把它当记事本用。
MAX_TODOS: Final[int] = 20

#: 单条正文的长度上限（字符）。
MAX_TODO_CONTENT_CHARS: Final[int] = 200

#: 状态 → 中文。界面上也用它，所以是公开常量。
STATUS_LABEL: Final[dict[str, str]] = {
    "pending": "待办",
    "in_progress": "进行中",
    "completed": "已完成",
}

_STATUS_ORDER: Final[tuple[str, ...]] = ("in_progress", "pending", "completed")


class TodoError(ValueError):
    """清单不合法。**故意不是 `AppError`**：它的读者是模型，不是 HTTP 调用方。"""


@dataclass(frozen=True)
class Todo:
    """一条待办。没有 id：清单整份替换，条目不需要稳定身份。"""

    content: str
    status: str


def parse_todos(raw: Any) -> list[Todo]:
    """把模型给的 JSON 校验成一个清单；报错写成「第几项、哪里不对、合法值是什么」。"""
    if not isinstance(raw, list):
        got = type(raw).__name__
        raise TodoError(
            f"todos 必须是数组，收到 {got}。每项形如 {{'content': '…', 'status': 'pending'}}。"
        )

    if len(raw) > MAX_TODOS:
        raise TodoError(
            f"todos 最多 {MAX_TODOS} 项，收到 {len(raw)} 项。"
            "只列接下来要做的几步，不要把每一件小事都写进去。"
        )

    todos: list[Todo] = []
    seen: set[str] = set()
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise TodoError(f"第 {index} 项必须是对象，收到 {type(item).__name__}。")
        unknown = sorted(set(item) - {"content", "status"})
        if unknown:
            raise TodoError(f"第 {index} 项有多余字段 {unknown}；只接受 content 和 status。")

        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            raise TodoError(f"第 {index} 项的 content 不能为空。")
        text = content.strip()
        if len(text) > MAX_TODO_CONTENT_CHARS:
            raise TodoError(
                f"第 {index} 项的 content 有 {len(text)} 字，超过 {MAX_TODO_CONTENT_CHARS} 字上限。"
                "写成一句话即可。"
            )
        if text in seen:
            raise TodoError(f"第 {index} 项与前面的条目重复：{text}")
        seen.add(text)

        status = item.get("status")
        if status not in STATUS_LABEL:
            raise TodoError(
                f"第 {index} 项的 status 是 {status!r}，必须是 "
                "pending / in_progress / completed 之一。"
            )
        todos.append(Todo(content=text, status=status))

    return todos


def counts(todos: list[Todo]) -> dict[str, int]:
    """各状态的条数。零也留着键，前端不必判 undefined。"""
    tally = Counter(todo.status for todo in todos)
    return {status: tally.get(status, 0) for status in STATUS_LABEL}


def as_payload(todos: list[Todo]) -> list[dict[str, str]]:
    """回传给前端/落库的形状（纯 JSON）。"""
    return [{"content": todo.content, "status": todo.status} for todo in todos]


def render(todos: list[Todo]) -> str:
    """渲染成给模型看的一段人话；空清单单独一句，模型据此确认「确实清空了」。"""
    if not todos:
        return "待办清单已清空。"

    tally = counts(todos)
    parts = [
        f"{tally[status]} 项{STATUS_LABEL[status]}" for status in _STATUS_ORDER if tally[status]
    ]
    lines = [f"待办清单（共 {len(todos)} 项：{'，'.join(parts)}）："]
    for index, todo in enumerate(todos, start=1):
        lines.append(f"{index}. [{STATUS_LABEL[todo.status]}] {todo.content}")
    return "\n".join(lines)

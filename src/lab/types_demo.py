"""W1-D1：类型注解练习。

把一段「能跑但没类型」的数据处理脚本，重构成有类型、有函数拆分、有 docstring 的模块。

覆盖的知识点：
- TypedDict       : 描述「一行原始数据」的形状（只给类型检查器看）
- dataclass      : 领域对象（带方法、默认值）
- Generic        : 对任意类型都成立的工具函数
- Protocol       : 轻量接口，为 W1-D5 的多 provider 抽象打地基
- Optional/Union : 处理「可能没有」和「两种类型之一」

跑法：
    uv run python -m lab.types_demo
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol, TypedDict, runtime_checkable


# ---------------------------------------------------------------------------
# 1) TypedDict：描述「一行原始数据」长什么样
#    运行时不校验，只是告诉类型检查器（mypy）每个键是什么类型。
# ---------------------------------------------------------------------------
class RawRow(TypedDict):
    name: str          # 学生姓名
    score: int         # 分数（0-100）
    tags: list[str]    # 标签，比如 ["math", "cs"]


# ---------------------------------------------------------------------------
# 2) dataclass：需要「对象 + 方法 + 默认值」时用它
#    和 TypedDict 的分工：TypedDict 描述字典形状；dataclass 造真正能带行为的对象。
# ---------------------------------------------------------------------------
@dataclass
class Student:
    name: str
    score: int
    tags: list[str]

    def is_pass(self, line: int = 60) -> bool:
        """是否及格（及格线默认 60 分）。"""
        return self.score >= line

    def label(self) -> str:
        """给个展示用的简短标签。"""
        return f"{self.name}({self.score})"


# ---------------------------------------------------------------------------
# 3) Generic：写「对任意类型都成立」的工具函数
#    3.12 的 PEP 695 语法：方括号里声明类型参数 T，函数自动变成泛型。
# ---------------------------------------------------------------------------
def first[T](items: list[T]) -> T | None:
    """返回列表第一个元素；空列表返回 None。"""
    return items[0] if items else None


def chunk(items: list[T], size: int) -> list[list[T]]:
    """把列表按 size 切成若干小列表；size <= 0 时抛 ValueError。"""
    if size <= 0:
        raise ValueError("size 必须为正整数")
    return [items[i : i + size] for i in range(0, len(items), size)]


# ---------------------------------------------------------------------------
# 4) Protocol：结构化的「接口」
#    只要对象有 complete(prompt)->str 这个方法，就算满足 ChatProvider，
#    不需要显式继承 —— 这正是 W1-D5 里三个 provider 的统一抽象方式。
# ---------------------------------------------------------------------------
@runtime_checkable                    # 加它才能用 isinstance 做运行时判断
class ChatProvider(Protocol):
    def complete(self, prompt: str) -> str:
        """给一段提示，返回模型回复。"""
        ...                           # 方法体用 ... 占位（Protocol 的惯用写法）


class MockProvider:
    """一个假的 provider，用来在本地跑通流程，不花钱。"""

    def complete(self, prompt: str) -> str:
        """不调真模型，直接把提示包一层返回。"""
        return f"[mock] 收到：{prompt}"


# ---------------------------------------------------------------------------
# 5) 带完整注解的业务函数（每个都有参数注解 + 返回值注解 + docstring）
# ---------------------------------------------------------------------------
def parse_rows(rows: list[RawRow]) -> list[Student]:
    """把原始行转成 Student 对象；分数越界（<0 或 >100）的行直接丢弃。"""
    students: list[Student] = []
    for r in rows:
        if 0 <= r["score"] <= 100:
            students.append(Student(name=r["name"], score=r["score"], tags=r["tags"]))
    return students


def average_score(students: list[Student]) -> Optional[float]:
    """计算平均分；列表为空时返回 None（而不是 0，避免「没数据」和「全 0 分」混淆）。"""
    if not students:
        return None
    return sum(s.score for s in students) / len(students)


def top_student(students: list[Student]) -> Optional[Student]:
    """返回分数最高的学生；空列表返回 None。"""
    return max(students, key=lambda s: s.score) if students else None


def summarize(students: list[Student], provider: ChatProvider) -> str:
    """用 provider 生成一句总结；provider 可以是任意实现了 complete 的对象。"""
    if not students:
        return "没有数据。"
    avg = average_score(students)
    passed = sum(1 for s in students if s.is_pass())
    prompt = f"共 {len(students)} 人，及格 {passed} 人，平均分 {avg:.1f}"
    return provider.complete(prompt)


def to_id(value: int | str) -> int:
    """把 int 或数字字符串统一转成 int（演示 Union 用法）。"""
    return int(value)


# ---------------------------------------------------------------------------
# 6) 入口：造点样例数据跑一遍
# ---------------------------------------------------------------------------
def main() -> int:
    raw: list[RawRow] = [
        {"name": "alice", "score": 92, "tags": ["math"]},
        {"name": "bob", "score": 58, "tags": ["cs"]},
        {"name": "carol", "score": 77, "tags": ["math", "cs"]},
        {"name": "dave", "score": 120, "tags": []},   # 越界，会被 parse_rows 丢弃
    ]

    students = parse_rows(raw)
    print("学生：", [s.label() for s in students])
    print("平均分：", average_score(students))
    print("第一名：", top_student(students))
    print("第一个：", first(students))
    print("切成 2 组：", [[s.name for s in group] for group in chunk(students, 2)])
    print("to_id('42') =", to_id("42"))

    # Protocol 的用法：传入任何「有 complete 方法」的对象即可
    provider: ChatProvider = MockProvider()
    print("总结：", summarize(students, provider))

    # runtime_checkable 让 isinstance 在运行时也能判断
    print("isinstance(provider, ChatProvider) =", isinstance(provider, ChatProvider))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

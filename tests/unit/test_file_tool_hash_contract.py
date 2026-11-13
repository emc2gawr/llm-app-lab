"""W8-B3：守「模型看得见哈希」这条契约，以及整份覆盖的完整链路。

## 为什么必须单独一个文件

`test_file_tools_write.py` 直接调 `file_tools.write_file(...)`，那些测试天然
能拿到 `FileOutcome.data`；而**模型只能看到 `ToolResult.content`** ——
`data` 不会进入 `role="tool"` 消息。所以"哈希放在 data 里"这件事在单元
测试里是完美的，在真机上却让整份覆盖永远失败。

真机复现（W8-B3 验收时抓到的）：
    用户：「读一下 existing.txt，然后告诉我它现在的内容哈希是多少」
    模型：「`read_file` 返回的是带行号的内容，没有附带 sha256 字段，
          工具本身也不提供计算文件哈希的能力。所以我现在无法告诉你。」

这个文件把「模型视角」当成被测对象：只从 `content` 里取信息，再拿它去
调用 `write_file`，走通了才算这条能力真的可用。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from lab.agent import file_tools
from lab.agent.tools import ToolRegistry, ToolResult, build_default_registry

# 正文里那一行的真实形状（`_digest()` 是 sha256 的前 12 位十六进制）。
_HASH_LINE = re.compile(r"整份文件的 sha256：([0-9a-f]{12})")


def _hash_seen_by_model(content: str) -> str | None:
    """**只从正文里**找哈希 —— 模拟模型的信息来源。"""
    match = _HASH_LINE.search(content)
    return match.group(1) if match else None


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    return work


async def _call(registry: ToolRegistry, name: str, **arguments: object) -> ToolResult:
    import json

    return await registry.invoke(name, json.dumps(arguments))


# ============================================================ 正文里有哈希


def test_read_file_shows_the_hash_in_the_text_not_only_in_data(root: Path) -> None:
    """核心断言：哈希必须能从**正文**里读到。

    这条如果红了，说明有人把哈希挪回 `data` 里 —— 单元测试照样全绿，
    但模型拿不到它，`mode="overwrite"` 整条路径不可用。
    """
    (root / "a.txt").write_text("hello original\n", encoding="utf-8")

    outcome = file_tools.read_file(root, "a.txt")

    # `data` 里没有也不影响 —— 模型看不到 `data`，正文里有才是关键。
    assert _hash_seen_by_model(outcome.content) is not None


def test_the_hash_in_the_text_matches_what_overwrite_expects(root: Path) -> None:
    """正文里的哈希必须**正好**是 `expected_hash` 要的值。

    这两处各算各的（正文用 `_digest(raw)`，覆盖时用 `_existing_digest(target)`）
    是非常容易漂移的一对：一个改归一化、另一个没改，模型就会拿到一个永远
    对不上的哈希，然后无限重试。
    """
    payload = "第一行\n第二行\n"
    (root / "a.txt").write_text(payload, encoding="utf-8")

    shown = _hash_seen_by_model(file_tools.read_file(root, "a.txt").content)
    outcome = file_tools.write_file(
        root, "a.txt", "新内容\n", mode="overwrite", expected_hash=shown
    )

    assert outcome.data["operation"] == "update"
    assert (root / "a.txt").read_text(encoding="utf-8") == "新内容\n"


def test_the_hash_covers_the_whole_file_even_when_only_one_page_is_read(root: Path) -> None:
    """翻页读第 100 行时，正文里的哈希仍然是**整份文件**的。

    否则模型从最后一页拿到的哈希只覆盖那几行，覆盖时必然对不上 ——
    而大文件正是最需要分页读的地方。
    """
    body = "".join(f"line-{index}\n" for index in range(1, 201))
    (root / "big.txt").write_text(body, encoding="utf-8")

    first_page = _hash_seen_by_model(file_tools.read_file(root, "big.txt").content)
    last_page = _hash_seen_by_model(
        file_tools.read_file(root, "big.txt", offset=190, limit=20).content
    )

    assert first_page is not None and last_page is not None
    assert first_page == last_page
    # 用最后一页读到的哈希覆盖也要成功（`FileOutcome` 没有 ok 字段，成功即不抛）。
    outcome = file_tools.write_file(
        root, "big.txt", "done\n", mode="overwrite", expected_hash=last_page
    )
    assert outcome.data["operation"] == "update"
    assert (root / "big.txt").read_text(encoding="utf-8") == "done\n"


# ============================================================ 模型视角的完整链路


async def test_model_can_overwrite_an_existing_file_using_only_visible_text(
    root: Path,
) -> None:
    """把「模型能看到的」当成唯一信息来源，走完整条覆盖链路。

    步骤与真机里模型的动线一致：`read_file` → 从正文里抠哈希 → `write_file`。
    任何一步需要 `data` 才能完成，这条就红。
    """
    (root / "existing.txt").write_text("hello original\n", encoding="utf-8")
    registry = build_default_registry(file_root=root)

    read_back = await _call(registry, "read_file", path="existing.txt")
    assert read_back.ok is True

    hash_from_text = _hash_seen_by_model(read_back.content)
    assert hash_from_text is not None, (
        "模型在 read_file 的正文里找不到 sha256 —— write_file(mode='overwrite') 会因此永远失败"
    )

    written = await _call(
        registry,
        "write_file",
        path="existing.txt",
        content="hello replaced\n",
        mode="overwrite",
        expected_hash=hash_from_text,
    )

    assert written.ok is True
    assert (root / "existing.txt").read_text(encoding="utf-8") == "hello replaced\n"


async def test_a_stale_hash_from_the_text_is_refused(root: Path) -> None:
    """正文读到的哈希，在文件被别人改过之后必须失效。

    这是版本守卫的全部意义：模型读 → 用户改 → 模型写，中间那次改动不能被
    静默吞掉。用"两次 read 之间插一次手工修改"来造这个场景。
    """
    (root / "a.txt").write_text("v1\n", encoding="utf-8")
    registry = build_default_registry(file_root=root)

    stale = _hash_seen_by_model((await _call(registry, "read_file", path="a.txt")).content)
    assert stale is not None
    (root / "a.txt").write_text("v2 by user\n", encoding="utf-8")

    result = await _call(
        registry,
        "write_file",
        path="a.txt",
        content="v3 by agent\n",
        mode="overwrite",
        expected_hash=stale,
    )

    assert result.ok is False
    assert result.error is not None and "已经变了" in result.error
    assert (root / "a.txt").read_text(encoding="utf-8") == "v2 by user\n"


async def test_create_mode_still_refuses_an_existing_file_without_touching_it(
    root: Path,
) -> None:
    """`create` 撞已存在时，文件内容一个字节都不能变，且错误里要指向正确做法。"""
    (root / "a.txt").write_text("original\n", encoding="utf-8")
    registry = build_default_registry(file_root=root)

    result = await _call(registry, "write_file", path="a.txt", content="new\n")

    assert result.ok is False
    assert result.error is not None
    assert "已经存在" in result.error
    assert "edit_file" in result.error
    assert (root / "a.txt").read_text(encoding="utf-8") == "original\n"

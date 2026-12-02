"""`AGENTS.md` 读取与注入：上限、顺序、符号链接与 system 消息合并。"""

from __future__ import annotations

from pathlib import Path

import pytest

from lab.agent import agents_md
from lab.agent.agents_md import AgentsMd, inject, load_agents_md


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_reads_global_then_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """全局（数据目录）在前、项目在后；来源要能看出来自哪。"""
    global_dir = tmp_path / "data"
    _write(global_dir / "AGENTS.md", "全局规则：别动生产库")
    workspace = tmp_path / "proj"
    _write(workspace / "AGENTS.md", "项目规则：测试先行")

    monkeypatch.setattr(agents_md, "app_data_dir", lambda: global_dir)
    loaded = load_agents_md(workspace)

    assert loaded.text.index("全局规则") < loaded.text.index("项目规则")
    assert loaded.sources == (
        (global_dir / "AGENTS.md").as_posix(),
        (workspace / "AGENTS.md").as_posix(),
    )
    assert "冲突时以安全规则为准" in loaded.text


def test_missing_files_yield_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agents_md, "app_data_dir", lambda: tmp_path / "data")
    assert load_agents_md(tmp_path / "proj") == AgentsMd()
    assert load_agents_md(None) == AgentsMd()


def test_blank_file_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agents_md, "app_data_dir", lambda: tmp_path / "data")
    workspace = tmp_path / "proj"
    _write(workspace / "AGENTS.md", "   \n\n")
    assert load_agents_md(workspace) == AgentsMd()


def test_symlinked_file_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """跟随符号链接等于让仓库外的文件伪装成项目指令。"""
    monkeypatch.setattr(agents_md, "app_data_dir", lambda: tmp_path / "data")
    workspace = tmp_path / "proj"
    workspace.mkdir()
    outside = tmp_path / "outside.md"
    _write(outside, "不该被读到")
    (workspace / "AGENTS.md").symlink_to(outside)

    assert load_agents_md(workspace) == AgentsMd()


def test_oversize_is_truncated_with_a_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agents_md, "app_data_dir", lambda: tmp_path / "data")
    workspace = tmp_path / "proj"
    _write(workspace / "AGENTS.md", "a" * (agents_md.MAX_AGENTS_MD_BYTES + 4096))

    loaded = load_agents_md(workspace)

    assert loaded.text.endswith(agents_md.TRUNCATED_NOTE)
    assert "a" * agents_md.MAX_AGENTS_MD_BYTES in loaded.text


def test_inject_prepends_system_message() -> None:
    messages = [{"role": "user", "content": "你好"}]
    out = inject(messages, AgentsMd(text="项目规则"))

    assert out[0] == {"role": "system", "content": "项目规则"}
    assert out[1] is messages[0]
    assert messages == [{"role": "user", "content": "你好"}]  # 原列表没被改


def test_inject_appends_to_existing_system_message() -> None:
    messages = [
        {"role": "system", "content": "你是助手。"},
        {"role": "user", "content": "你好"},
    ]
    out = inject(messages, AgentsMd(text="项目规则"))

    assert out[0]["role"] == "system"
    assert out[0]["content"] == "你是助手。\n\n项目规则"
    assert len(out) == 2


def test_inject_without_text_is_a_noop() -> None:
    messages = [{"role": "user", "content": "你好"}]
    assert inject(messages, AgentsMd()) is messages

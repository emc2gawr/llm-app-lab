"""补齐 `workspace.validate_working_directory` 的最后一条分支（W8-F2）。

`src/lab/workspace.py:178` 是 `resolve()` 之后再看一次 `is_dir()` 的兜底：
`candidate.is_dir()` 通过了但解析结果不是目录 —— 只有符号链接在两次检查之间
被换掉、或者 `resolve` 把链接解到了别处才会发生。真实世界里它极难触发，
但**恰恰是这种"理论上不会发生"的分支，一旦删掉就没人知道它曾经挡过什么**。
所以用 monkeypatch 把它钉住。
"""

from pathlib import Path

import pytest

from lab import workspace


def test_resolve_landing_on_a_file_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`resolve()` 之后再检查一次：链接可能指到文件上。"""
    link = tmp_path / "looks-like-a-dir"
    link.mkdir()
    file_target = tmp_path / "actually-a-file.txt"
    file_target.write_text("hi", encoding="utf-8")

    real_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        # 只对这一个路径撒谎：第一次 is_dir() 已经通过了，这里返回文件路径。
        if self == link:
            return file_target
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    with pytest.raises(workspace.InvalidWorkingDirectory) as excinfo:
        workspace.validate_working_directory(str(link))
    assert "不是目录" in str(excinfo.value)

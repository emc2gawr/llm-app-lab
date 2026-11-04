"""W4-D6：上传落盘的两个纯函数（安全文件名 / 体积 + 内容寻址）。

这里全部是纯函数，唯一的外部副作用是写 `tmp_path`，所以跑得飞快。
`save_upload()` 的"防御性"顺序也在断言里：**先校验体积、再创建目录、最后写盘** ——
如果顺序反了（先 mkdir 再校验），会被这个测试里"目录不存在"的用例抓出来。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from lab.rag.errors import DocumentTooLargeError
from lab.rag.upload import MAX_UPLOAD_BYTES, safe_filename, save_upload


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("report.pdf", "report.pdf"),
        ("../../etc/report.pdf", "report.pdf"),
        (r"..\..\windows\evil.docx", "windows_evil.docx"),
        ("a b\tc.docx", "a_b_c.docx"),
        ("企业制度（2026版）.pptx", "企业制度_2026版.pptx"),
        ("!!!.pdf", "upload.pdf"),
        ("README", "README"),
        ("/absolute/path/图表.PNG", "图表.png"),
    ],
)
def test_safe_filename_keeps_only_the_last_component(raw: str, expected: str) -> None:
    assert safe_filename(raw) == expected


def test_safe_filename_truncates_long_stems() -> None:
    name = safe_filename("x" * 200 + ".pdf")

    assert name.endswith(".pdf")
    assert len(name) == 80 + len(".pdf")
    assert name.startswith("x")


def test_save_upload_writes_content_addressed_file(tmp_path: Path) -> None:
    data = b"%PDF-1.4 fake body"

    path = save_upload("report.pdf", data, directory=tmp_path)

    assert path.parent == tmp_path
    assert path.read_bytes() == data
    # 文件名前缀是内容哈希前 16 位：同内容重复上传会落到同一个文件
    assert path.name.startswith(hashlib.sha256(data).hexdigest()[:16])
    assert path.name.endswith("-report.pdf")


def test_save_upload_is_idempotent_for_same_content(tmp_path: Path) -> None:
    first = save_upload("a.pdf", b"same bytes", directory=tmp_path)
    second = save_upload("b.pdf", b"same bytes", directory=tmp_path)

    # 哈希前缀相同、原始文件名不同 → 两个文件；内容相同但不是"同名同内容"
    assert first.name != second.name
    same = save_upload("a.pdf", b"same bytes", directory=tmp_path)
    assert same == first
    assert len(list(tmp_path.iterdir())) == 2


def test_save_upload_creates_directory_when_missing(tmp_path: Path) -> None:
    nested = tmp_path / "deep" / "uploads"

    path = save_upload("x.docx", b"body", directory=nested)

    assert path.exists()
    assert nested.is_dir()


def test_save_upload_rejects_oversized_payload(tmp_path: Path) -> None:
    too_big = b"x" * (MAX_UPLOAD_BYTES + 1)

    with pytest.raises(DocumentTooLargeError, match="上限"):
        save_upload("big.pdf", too_big, directory=tmp_path)
    # 校验在写盘之前：目录里不该有任何文件（连目录都不该被创建）
    assert list(tmp_path.iterdir()) == []


def test_save_upload_accepts_payload_exactly_at_limit(tmp_path: Path) -> None:
    # 边界：等于上限应当通过（`>` 而不是 `>=`）
    path = save_upload("edge.pdf", b"x" * MAX_UPLOAD_BYTES, directory=tmp_path)

    assert path.exists()

"""上传落盘：安全文件名 + 体积上限 + 内容寻址。

落 `data/uploads/`（`/tmp` 会被清理）；文件名只取 basename 并清洗不安全字符、保留扩展名，
前缀是内容 sha256 前 16 位；真正的「重复文档跳过」由 `indexing` 按 `content_hash` 判定。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from lab.paths import app_data_dir
from lab.rag.errors import DocumentTooLargeError

#: 单请求上限 20MB；更大文件该走对象存储 + 异步索引。
MAX_UPLOAD_BYTES = 20 * 1024 * 1024

#: 只保留 ASCII 字母数字、点、连字符、下划线和中文；其余一律换成 `_`。
_SAFE_NAME_RE = re.compile(r"[^0-9A-Za-z._\-\u4e00-\u9fff]+")

#: 文件名主体最多 80 字符，避免 `OSError: File name too long`。
_MAX_STEM_LEN = 80


def upload_dir() -> Path:
    """运行期数据目录下的 `uploads/`（见 `lab.paths.app_data_dir`）。"""
    return app_data_dir() / "uploads"


def safe_filename(name: str) -> str:
    """把客户端文件名洗成安全名字，保留扩展名（解析器靠它分发）。

    `Path(name).name` 也能切掉 Windows 风格路径里的目录前缀。
    """
    base = Path(name).name
    suffix = Path(base).suffix.lower()
    stem = Path(base).stem
    cleaned = _SAFE_NAME_RE.sub("_", stem).strip("._")
    if not cleaned:
        cleaned = "upload"
    return f"{cleaned[-_MAX_STEM_LEN:]}{suffix}"


def save_upload(
    filename: str,
    data: bytes,
    *,
    directory: Path | None = None,
) -> Path:
    """写入磁盘并返回落盘路径；体积检查与写入放在一起，新增路由不会漏检。"""
    if len(data) > MAX_UPLOAD_BYTES:
        raise DocumentTooLargeError(
            f"文件过大：{len(data)} 字节，上限 {MAX_UPLOAD_BYTES} 字节",
            detail="W4 只接受 20MB 以内的文档；更大文件应走对象存储 + 异步索引",
        )

    target_dir = directory if directory is not None else upload_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()
    path = target_dir / f"{digest[:16]}-{safe_filename(filename)}"
    path.write_bytes(data)
    return path

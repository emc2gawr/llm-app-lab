"""W4-D6：上传文件落盘（安全文件名 + 体积上限 + 内容寻址）。

三条规矩：

1. **落仓库内的 `data/uploads/`，不落 `/tmp`**：索引完 `/tmp` 会被系统清理，
   过两天想复现"某个 PDF 检索不出来"就找不到原文件了。`data/` 进 `.gitignore`，
   不进版本库。
2. **文件名不用客户端给的原样**：客户端可能传 `../../etc/passwd`、绝对路径、
   超长中文名或者不含扩展名。先取 basename，再把不安全字符换成 `_`，扩展名
   单独保留（解析器靠它分发）。
3. **内容寻址**：文件名前缀是内容 sha256 的前 16 位，同一份内容重复上传会写到
   同一个文件，天然省磁盘；真正的"重复文档跳过"由 `indexing.index_document`
   按 `documents.content_hash` 判定，不靠文件名。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from lab.paths import app_data_dir
from lab.rag.errors import DocumentTooLargeError

#: 20MB 是"一份正常 PDF/PPT"的量级；再大就该走对象存储 + 异步任务，
#: 而不是让一个 HTTP 请求既读文件又解析又向量化。
MAX_UPLOAD_BYTES = 20 * 1024 * 1024

#: 只保留 ASCII 字母数字、点、连字符、下划线和中文；其余一律换成 `_`。
_SAFE_NAME_RE = re.compile(r"[^0-9A-Za-z._\-\u4e00-\u9fff]+")

#: 文件名主体最多 80 字符，避免 `OSError: File name too long`。
_MAX_STEM_LEN = 80


def upload_dir() -> Path:
    """运行期数据目录下的 `uploads/`（见 `lab.paths.app_data_dir`）。

    为什么不再自己拼 `parents[3]`：那个锚点只在 editable 安装下等于仓库根，
    装进 site-packages 后会指到 venv 里，上传的文件就"写进了虚空"。
    """
    return app_data_dir() / "uploads"


def safe_filename(name: str) -> str:
    """把客户端给的文件名洗成安全名字，同时保留扩展名。

    `Path(name).name` 在 Windows 路径上也能正确切掉前面的目录（`..\\evil.pdf`），
    这是比 `name.split("/")[-1]` 更稳的写法。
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
    """把上传内容写到磁盘，返回落盘路径。

    体积检查放在这里而不是路由层：这个函数是唯一"允许写用户数据"的地方，
    校验和写入放在一起，才不会出现"某个新路由忘了先检查大小"的洞。
    """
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

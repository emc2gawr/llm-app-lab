"""解析器入口：按扩展名分发到具体实现。

只有一个公开函数 `parse_document`。上层（D6 的 `POST /v1/documents`）只认这个入口，
所以后面加格式（.md/.html/.xlsx）只改这张表，不碰调用方。

为什么用表而不是 `if suffix == ".pdf": ... elif`：
新增格式时 diff 只有一行，且 `SUPPORTED_SUFFIXES` 能直接喂给 API 层做 400 校验
和前端上传框的 `accept` 属性 —— 一处定义，三处使用。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from lab.rag.errors import UnsupportedFormatError
from lab.rag.parsing.docx import parse_docx
from lab.rag.parsing.image import parse_image
from lab.rag.parsing.pdf import parse_pdf
from lab.rag.parsing.pptx import parse_pptx
from lab.rag.types import ParsedDocument

Parser = Callable[[Path], ParsedDocument]

_PARSERS: dict[str, Parser] = {
    ".pdf": parse_pdf,
    ".docx": parse_docx,
    ".pptx": parse_pptx,
    # 图片走同一条 OCR 链路，只是 MIME 不同
    ".png": parse_image,
    ".jpg": parse_image,
    ".jpeg": parse_image,
    ".webp": parse_image,
    ".bmp": parse_image,
}

SUPPORTED_SUFFIXES: frozenset[str] = frozenset(_PARSERS)
"""支持的文件后缀（小写，含点）。API 层和前端上传框都用它。"""


def parse_document(path: str | Path) -> ParsedDocument:
    """按扩展名选解析器并解析。不支持的后缀直接抛 `UnsupportedFormatError`。"""
    source = Path(path)
    parser = _PARSERS.get(source.suffix.lower())
    if parser is None:
        raise UnsupportedFormatError(
            f"不支持的文档格式：{source.suffix or '（无扩展名）'}",
            detail=f"支持：{', '.join(sorted(_PARSERS))}",
        )
    return parser(source)

"""图片 / 扫描件的 OCR 解析：DashScope `qwen-vl-ocr-latest`（OpenAI 兼容接口）。

依赖外部服务（1~3s/张、按量计费、需上传图片，离线不可用）；本地 OCR 留在 `parse_image` 后面替换。
没配凭据时抛 `OcrNotConfiguredError` 而不是返回空文本，避免图片件被静默吞掉。
"""

from __future__ import annotations

import base64
from pathlib import Path

import httpx
from pydantic import SecretStr

from lab.core.config import Settings, get_settings
from lab.rag.errors import (
    EmptyTextLayerError,
    OcrNotConfiguredError,
    ParseError,
    UnsupportedFormatError,
)
from lab.rag.types import ParsedDocument, ParsedPage, TextBlock

_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}

# 提示词决定 OCR 的可用性：不加约束时视觉模型爱"总结"和"解释"，把 OCR 变成摘要。
# 明确要原文、要阅读顺序、表格用制表符，才能直接喂给 D4 的切片器。
_OCR_PROMPT = (
    "请把图片里的所有文字按阅读顺序原样输出，不要解释、不要总结、不要补全。"
    "如果是表格，用制表符分隔单元格、换行分隔行。"
)


def parse_image(path: Path) -> ParsedDocument:
    """把一张图片 OCR 成 `ParsedDocument`（单页，页码 1）。"""
    source = Path(path)
    if not source.is_file():
        raise ParseError(f"文件不存在：{source}")

    mime = _MIME_BY_SUFFIX.get(source.suffix.lower())
    if mime is None:
        raise UnsupportedFormatError(
            f"不支持的图片格式：{source.suffix or '（无扩展名）'}",
            detail=f"支持：{', '.join(sorted(_MIME_BY_SUFFIX))}",
        )

    settings = get_settings()
    api_key = _ocr_api_key(settings)

    data = source.read_bytes()
    if not data:
        raise ParseError(f"图片是空文件：{source.name}")
    if len(data) > settings.ocr_max_bytes:
        raise ParseError(
            f"图片过大：{len(data) / 1024 / 1024:.1f}MB",
            detail=(
                f"上限 {settings.ocr_max_bytes / 1024 / 1024:.0f}MB（base64 编码后还要膨胀约 1/3，"
                "多数视觉接口对请求体有硬上限）。先压缩或切页。"
            ),
        )

    text = _call_ocr(data, mime, settings, api_key)
    if not text.strip():
        raise EmptyTextLayerError(
            f"OCR 没有识别出任何文字：{source.name}",
            detail="确认图片是文字类内容；纯照片/图表没有可检索文字层。",
        )

    page = ParsedPage(
        page_number=1,
        width=0.0,
        height=0.0,
        blocks=(TextBlock(text=text.strip(), bbox=(0.0, 0.0, 0.0, 0.0), block_number=0),),
    )
    return ParsedDocument(
        source_name=source.name,
        doc_type="image",
        pages=(page,),
        meta={
            "page_mode": "ocr",
            "ocr_model": settings.ocr_model,
            "image_bytes": str(len(data)),
        },
    )


def _ocr_api_key(settings: Settings) -> SecretStr:
    """取 OCR 凭据；没配就抛可操作的错误。"""
    if settings.ocr_provider != "api":
        raise OcrNotConfiguredError(
            f"OCR 已被关闭（OCR_PROVIDER={settings.ocr_provider}）",
            detail="改成 OCR_PROVIDER=api，或别把图片文件喂给解析链路。",
        )
    key = settings.ocr_api_key or settings.embedding_api_key
    if key is None:
        raise OcrNotConfiguredError(
            "没有配置 OCR 凭据：OCR_API_KEY 为空，EMBEDDING_API_KEY 也没有",
            detail="在 .env 里加 OCR_API_KEY=sk-xxx（DashScope），或干脆复用 EMBEDDING_API_KEY。",
        )
    return key


def _call_ocr(data: bytes, mime: str, settings: Settings, api_key: SecretStr) -> str:
    """一次同步 HTTP 调用。同步是有意的：解析是离线批处理，不需要并发原语。"""
    encoded = base64.b64encode(data).decode("ascii")
    payload = {
        "model": settings.ocr_model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}},
                    {"type": "text", "text": _OCR_PROMPT},
                ],
            }
        ],
    }
    url = f"{settings.ocr_api_base.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key.get_secret_value()}",
        "Content-Type": "application/json",
    }

    try:
        response = httpx.post(url, json=payload, headers=headers, timeout=settings.ocr_timeout_s)
    except httpx.HTTPError as exc:
        # 网络层错误（DNS/连接/超时）统一收口，调用方不必区分 httpx 的十几个异常类型。
        raise ParseError(
            "调用 OCR 服务失败",
            detail=f"{type(exc).__name__}: {exc}",
        ) from exc

    if response.status_code >= 400:
        raise ParseError(
            f"OCR 服务返回 HTTP {response.status_code}",
            detail=response.text[:500],
        )
    return _extract_content(response.json())


def _extract_content(payload: object) -> str:
    """抠出 `content` 文本：视觉接口可能返回字符串，也可能返回 `[{"type":"text","text":...}]` 数组。"""
    if not isinstance(payload, dict):
        raise ParseError("OCR 响应不是 JSON 对象", detail=str(payload)[:500])

    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ParseError("OCR 响应里没有 choices", detail=str(payload)[:500])

    first = choices[0]
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None

    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    raise ParseError(
        "OCR 响应格式不认识（content 既不是字符串也不是数组）", detail=str(payload)[:500]
    )

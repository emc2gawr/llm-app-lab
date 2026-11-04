"""图片 OCR 链路的单元测试：全部用 `respx` 打桩，**不发真实网络请求、不花钱**。

打桩的层次很关键：桩打在 HTTP 层（respx），而不是把 `_call_ocr` 整个换掉。
这样请求体（base64 data URI、model、prompt）、鉴权头、超时都被真实执行和断言 ——
"OCR 到底发了什么给服务端"正是这一层最容易写错、也最难在真机上复现的部分。

配置用 `Settings.model_validate({...})` 显式给全，不读 `.env`：
否则开发机上跑绿、CI 上（没有 .env）跑红，或者反过来。
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from PIL import Image as PilImage

from lab.core.config import Settings
from lab.rag.errors import (
    EmptyTextLayerError,
    OcrNotConfiguredError,
    ParseError,
    UnsupportedFormatError,
)
from lab.rag.parsing import image as image_module
from lab.rag.parsing import parse_document
from lab.rag.parsing.image import parse_image

_OCR_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"


def _settings(**overrides: object) -> Settings:
    """所有测试共用的配置：显式给全，尤其把两个 key 显式置 None。"""
    payload: dict[str, object] = {
        "LLM_API_KEY": "sk-test-hermetic",
        "OCR_API_KEY": None,
        "EMBEDDING_API_KEY": None,
    }
    payload.update(overrides)
    return Settings.model_validate(payload)


def _patch_settings(monkeypatch: pytest.MonkeyPatch, **overrides: object) -> None:
    monkeypatch.setattr(image_module, "get_settings", lambda: _settings(**overrides))


def _ok_body(text: str) -> dict[str, object]:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


@pytest.fixture()
def png_file(tmp_path: Path) -> Path:
    path = tmp_path / "scan.png"
    PilImage.new("RGB", (16, 16), "white").save(path)
    return path


@respx.mock
def test_ocr_success_returns_single_page(monkeypatch: pytest.MonkeyPatch, png_file: Path) -> None:
    _patch_settings(monkeypatch, OCR_API_KEY="sk-ocr-test")
    route = respx.post(_OCR_URL).mock(
        return_value=httpx.Response(200, json=_ok_body("企业制度\n第一章 总则"))
    )

    parsed = parse_image(png_file)

    assert parsed.doc_type == "image"
    assert parsed.page_count == 1
    assert parsed.pages[0].page_number == 1
    assert "第一章 总则" in parsed.text
    assert parsed.meta["ocr_model"] == "qwen-vl-ocr-latest"
    assert parsed.meta["page_mode"] == "ocr"

    request = route.calls[0].request
    body = json.loads(request.content)
    assert body["model"] == "qwen-vl-ocr-latest"
    content = body["messages"][0]["content"]
    assert content[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "原样输出" in content[1]["text"]


@respx.mock
def test_ocr_falls_back_to_embedding_key(monkeypatch: pytest.MonkeyPatch, png_file: Path) -> None:
    """只配了 EMBEDDING_API_KEY 也应该能用（同一个 DashScope 账号）。"""
    _patch_settings(monkeypatch, EMBEDDING_API_KEY="sk-emb-test")
    route = respx.post(_OCR_URL).mock(return_value=httpx.Response(200, json=_ok_body("文字")))

    parse_image(png_file)

    assert route.calls[0].request.headers["authorization"] == "Bearer sk-emb-test"


def test_missing_credentials_raises_actionable_error(
    monkeypatch: pytest.MonkeyPatch, png_file: Path
) -> None:
    """没配凭据必须在解析阶段炸，而不是返回空文本让检索永远命中不到。"""
    _patch_settings(monkeypatch)

    with pytest.raises(OcrNotConfiguredError) as exc_info:
        parse_image(png_file)

    assert exc_info.value.code == "ocr_not_configured"
    assert "OCR_API_KEY" in exc_info.value.message


def test_provider_none_raises_not_configured(
    monkeypatch: pytest.MonkeyPatch, png_file: Path
) -> None:
    _patch_settings(monkeypatch, OCR_PROVIDER="none", OCR_API_KEY="sk-ocr-test")

    with pytest.raises(OcrNotConfiguredError):
        parse_image(png_file)


@respx.mock
def test_http_error_becomes_parse_error(monkeypatch: pytest.MonkeyPatch, png_file: Path) -> None:
    _patch_settings(monkeypatch, OCR_API_KEY="sk-ocr-test")
    respx.post(_OCR_URL).mock(return_value=httpx.Response(500, text="upstream exploded"))

    with pytest.raises(ParseError) as exc_info:
        parse_image(png_file)

    assert "500" in exc_info.value.message


@respx.mock
def test_network_error_becomes_parse_error(monkeypatch: pytest.MonkeyPatch, png_file: Path) -> None:
    _patch_settings(monkeypatch, OCR_API_KEY="sk-ocr-test")
    respx.post(_OCR_URL).mock(side_effect=httpx.ConnectError("boom"))

    with pytest.raises(ParseError) as exc_info:
        parse_image(png_file)

    assert "调用 OCR 服务失败" in exc_info.value.message


@respx.mock
def test_blank_ocr_result_raises_empty_text_layer(
    monkeypatch: pytest.MonkeyPatch, png_file: Path
) -> None:
    _patch_settings(monkeypatch, OCR_API_KEY="sk-ocr-test")
    respx.post(_OCR_URL).mock(return_value=httpx.Response(200, json=_ok_body("   \n")))

    with pytest.raises(EmptyTextLayerError):
        parse_image(png_file)


@respx.mock
def test_multimodal_content_array_is_joined(
    monkeypatch: pytest.MonkeyPatch, png_file: Path
) -> None:
    """视觉接口的 content 可能是字符串，也可能是 `[{"type":"text",...}]` 数组。"""
    _patch_settings(monkeypatch, OCR_API_KEY="sk-ocr-test")
    body = {
        "choices": [
            {
                "message": {
                    "content": [
                        {"type": "text", "text": "第一段"},
                        {"type": "text", "text": "第二段"},
                    ]
                }
            }
        ]
    }
    respx.post(_OCR_URL).mock(return_value=httpx.Response(200, json=body))

    parsed = parse_image(png_file)

    assert parsed.text == "第一段\n第二段"


@respx.mock
def test_unexpected_payload_raises_parse_error(
    monkeypatch: pytest.MonkeyPatch, png_file: Path
) -> None:
    _patch_settings(monkeypatch, OCR_API_KEY="sk-ocr-test")
    respx.post(_OCR_URL).mock(return_value=httpx.Response(200, json={"error": "bad"}))

    with pytest.raises(ParseError) as exc_info:
        parse_image(png_file)

    assert "choices" in exc_info.value.message


def test_oversized_image_is_rejected_before_upload(
    monkeypatch: pytest.MonkeyPatch, png_file: Path
) -> None:
    """超限要在本地就拒，别把 10MB 图片 base64 成 13MB 请求体再等上游 413。"""
    _patch_settings(monkeypatch, OCR_API_KEY="sk-ocr-test", OCR_MAX_BYTES="10")

    with pytest.raises(ParseError) as exc_info:
        parse_image(png_file)

    assert "图片过大" in exc_info.value.message


def test_empty_file_is_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_settings(monkeypatch, OCR_API_KEY="sk-ocr-test")
    path = tmp_path / "zero.png"
    path.write_bytes(b"")

    with pytest.raises(ParseError) as exc_info:
        parse_image(path)

    assert "空文件" in exc_info.value.message


def test_unsupported_image_suffix_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_settings(monkeypatch, OCR_API_KEY="sk-ocr-test")
    path = tmp_path / "anim.gif"
    path.write_bytes(b"GIF89a")

    with pytest.raises(UnsupportedFormatError):
        parse_image(path)


@respx.mock
def test_parse_document_dispatches_image(monkeypatch: pytest.MonkeyPatch, png_file: Path) -> None:
    _patch_settings(monkeypatch, OCR_API_KEY="sk-ocr-test")
    respx.post(_OCR_URL).mock(return_value=httpx.Response(200, json=_ok_body("图片里的字")))

    parsed = parse_document(png_file)

    assert parsed.doc_type == "image"
    assert parsed.source_name == "scan.png"

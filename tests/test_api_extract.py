"""W2-D3：结构化抽取 API 测试（TestClient，不联网、不花钱）。"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from lab.api.deps import get_client
from lab.api.main import create_app
from lab.core.cost import Usage
from lab.providers.base import LLMResponse


class _FakeExtractClient:
    """只实现抽取端点用到的 `default_model` / `complete`。"""

    default_model = "deepseek/deepseek-flash"

    def __init__(self, *, content: str) -> None:
        self._content = content
        self.last_messages: list[dict[str, str]] | None = None
        self.last_response_format: dict[str, Any] | None = None

    def complete(
        self,
        prompt: str | list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        assert isinstance(prompt, list)
        self.last_messages = prompt
        self.last_response_format = response_format
        return LLMResponse(
            content=self._content,
            model="deepseek-flash",
            provider="deepseek",
            usage=Usage(prompt_tokens=10, completion_tokens=8),
            cost_usd=0.00002,
        )


def _client_with(fake: _FakeExtractClient) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_client] = lambda: fake
    return TestClient(app)


def _schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "姓名"},
            "age": {"type": "integer", "description": "年龄"},
            "skills": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["name", "age"],
    }


def test_extract_success_returns_validated_json() -> None:
    """合法 JSON：响应包装成统一结构，且 response_format 已透传给客户端。"""
    fake = _FakeExtractClient(
        content='{"name": "张三", "age": 30, "skills": ["Python", "FastAPI"]}'
    )
    client = _client_with(fake)

    resp = client.post(
        "/v1/extract",
        json={"text": "张三今年30岁，擅长 Python 和 FastAPI。", "schema": _schema()},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["object"] == "extraction"
    assert body["model"] == "deepseek-flash"
    assert body["provider"] == "deepseek"
    assert body["data"] == {
        "name": "张三",
        "age": 30,
        "skills": ["Python", "FastAPI"],
    }
    assert body["usage"] == {
        "prompt_tokens": 10,
        "completion_tokens": 8,
        "total_tokens": 18,
        "cost_usd": 0.00002,
    }
    assert body["id"].startswith("req-")
    assert fake.last_response_format == {"type": "json_object"}
    assert fake.last_messages is not None
    assert fake.last_messages[0]["role"] == "system"
    assert "JSON" in fake.last_messages[0]["content"]


def test_extract_invalid_json_returns_extraction_error() -> None:
    """非法 JSON：不能把模型原文直接返回给用户，要映射成明确的业务错误。"""
    client = _client_with(_FakeExtractClient(content="抱歉，我无法抽取这段文本。"))

    resp = client.post(
        "/v1/extract",
        json={"text": "随便一段乱文本", "schema": _schema()},
    )

    assert resp.status_code == 502
    body = resp.json()
    assert body["error"]["code"] == "extraction_error"
    assert "不是合法 JSON" in body["error"]["message"]


def test_extract_schema_mismatch_returns_extraction_error() -> None:
    """JSON 合法但缺少必填字段：Pydantic 校验必须拦住。"""
    client = _client_with(_FakeExtractClient(content='{"name": "张三"}'))

    resp = client.post(
        "/v1/extract",
        json={"text": "张三", "schema": _schema()},
    )

    assert resp.status_code == 502
    body = resp.json()
    assert body["error"]["code"] == "extraction_error"
    assert "不符合 schema" in body["error"]["message"]

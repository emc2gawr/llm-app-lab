"""W2-D3：结构化抽取 API 测试（TestClient，不联网、不花钱）。"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from lab.api.deps import get_client, get_usage_ledger
from lab.api.main import create_app
from lab.core.cost import Usage
from lab.core.usage import UsageLedger
from lab.providers.base import LLMResponse


class _FakeExtractClient:
    """只实现抽取端点用到的 `default_model` / `complete`。

    `content` 可以是单条字符串，也可以是按调用顺序消费的列表：
    - 单条字符串：每次调用都返回同一内容；
    - 列表：最后一次内容会重复返回，方便测试“重试后成功 / 重试耗尽”。
    """

    default_model = "deepseek/deepseek-flash"

    def __init__(self, *, content: str | list[str]) -> None:
        self._contents = [content] if isinstance(content, str) else list(content)
        self.calls = 0
        self.last_messages: list[dict[str, str]] | None = None
        self.last_response_format: dict[str, Any] | None = None
        self.messages_history: list[list[dict[str, str]]] = []

    def complete(
        self,
        prompt: str | list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        assert isinstance(prompt, list)
        self.calls += 1
        self.last_messages = prompt
        self.last_response_format = response_format
        self.messages_history.append(prompt)
        index = min(self.calls - 1, len(self._contents) - 1)
        return LLMResponse(
            content=self._contents[index],
            model="deepseek-flash",
            provider="deepseek",
            usage=Usage(prompt_tokens=10, completion_tokens=8),
            cost_usd=0.00002,
        )


def _client_with(fake: _FakeExtractClient, ledger: UsageLedger | None = None) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_client] = lambda: fake
    app.dependency_overrides[get_usage_ledger] = lambda: (
        ledger if ledger is not None else UsageLedger()
    )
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


def test_extract_repairs_trailing_comma_json() -> None:
    """模型输出尾逗号这类常见小毛病，json_repair 应先修复而不是直接判死。"""
    client = _client_with(
        _FakeExtractClient(
            content='{"name": "张三", "age": 30, "skills": ["Python",],}'
        )
    )

    resp = client.post(
        "/v1/extract",
        json={"text": "张三今年30岁，擅长 Python。", "schema": _schema()},
    )

    assert resp.status_code == 200
    assert resp.json()["data"] == {
        "name": "张三",
        "age": 30,
        "skills": ["Python"],
    }


def test_extract_retries_after_schema_mismatch() -> None:
    """第一次缺字段，第二次正确：应把错误反馈给模型并重试成功。"""
    fake = _FakeExtractClient(
        content=[
            '{"name": "张三"}',
            '{"name": "张三", "age": 30, "skills": ["Python"]}',
        ]
    )
    client = _client_with(fake)

    resp = client.post(
        "/v1/extract",
        json={"text": "张三今年30岁，擅长 Python。", "schema": _schema()},
    )

    assert resp.status_code == 200
    assert fake.calls == 2
    # 第二次请求 = 原始 system/user + 上一次 assistant 输出 + 用户纠错指令
    assert len(fake.messages_history[1]) == 4
    assert fake.messages_history[1][-2]["role"] == "assistant"
    assert "你上一次的输出不符合要求" in fake.messages_history[1][-1]["content"]
    assert '"age"' in fake.messages_history[1][-1]["content"]


def test_extract_retry_cost_is_recorded_for_every_attempt() -> None:
    """抽取重试也要记账：第一次失败、第二次成功，账本应有 2 条记录。"""
    fake = _FakeExtractClient(
        content=[
            '{"name": "张三"}',
            '{"name": "张三", "age": 30, "skills": ["Python"]}',
        ]
    )
    ledger = UsageLedger()
    client = _client_with(fake, ledger)

    resp = client.post(
        "/v1/extract",
        json={"text": "张三今年30岁，擅长 Python。", "schema": _schema()},
    )

    usage = ledger.snapshot()
    assert resp.status_code == 200
    assert fake.calls == 2
    assert usage["requests"] == 2
    assert usage["total_tokens"] == 36
    assert usage["cost_usd"] == 0.00004
    assert len(usage["recent"]) == 2
    assert all(item["request_id"] == resp.headers["X-Request-ID"] for item in usage["recent"])


def test_extract_retry_exhausted_returns_extraction_error() -> None:
    """连续 3 次都不合 schema：停止重试并返回 502，避免无限烧 token。"""
    fake = _FakeExtractClient(content='{"name": "张三"}')
    client = _client_with(fake)

    resp = client.post(
        "/v1/extract",
        json={"text": "张三", "schema": _schema()},
    )

    assert resp.status_code == 502
    assert fake.calls == 3
    assert resp.json()["error"]["code"] == "extraction_error"


def test_extract_nested_schema_validates_recursively() -> None:
    """嵌套 object 和 object 数组：动态 Pydantic 模型必须递归校验。"""
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "address": {
                "type": "object",
                "properties": {
                    "city": {"type": "string"},
                    "zip": {"type": "string"},
                },
                "required": ["city", "zip"],
            },
            "projects": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "stars": {"type": "integer"},
                    },
                    "required": ["title"],
                },
            },
        },
        "required": ["name", "address", "projects"],
    }
    content = (
        '{"name": "张三", "address": {"city": "上海", "zip": "200000"}, '
        '"projects": [{"title": "A", "stars": 3}, {"title": "B", "stars": 5}]}'
    )
    client = _client_with(_FakeExtractClient(content=content))

    resp = client.post(
        "/v1/extract",
        json={"text": "张三住在上海，做过 A 和 B 两个项目。", "schema": schema},
    )

    assert resp.status_code == 200
    assert resp.json()["data"] == {
        "name": "张三",
        "address": {"city": "上海", "zip": "200000"},
        "projects": [{"title": "A", "stars": 3}, {"title": "B", "stars": 5}],
    }

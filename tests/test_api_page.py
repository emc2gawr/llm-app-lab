"""W2-D5：首页 HTML 与浏览器流式演示入口的离线测试。"""

from fastapi.testclient import TestClient

from lab.api.main import create_app


def test_index_returns_html_page() -> None:
    """`GET /` 应该直接返回可用的打字机页面，而不是 404。"""
    client = TestClient(create_app())

    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "SSE 打字机" in response.text
    assert 'fetch("/v1/chat/completions"' in response.text
    assert "stream: true" in response.text
    assert "getReader()" in response.text

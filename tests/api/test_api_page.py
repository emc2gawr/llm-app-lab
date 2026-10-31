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


def test_index_page_exposes_m1_demo_sections() -> None:
    """W3-D6：这一个页面要能演示 M1 的五个验收点，而不是只有打字机。"""
    client = TestClient(create_app())

    page = client.get("/").text

    # 四个 tab 缺一个，就说明「一个页面演示 M1 各功能」没做到
    for marker in ("① 对话（SSE）", "② 结构化抽取", "③ 运行状态", "④ M1 验收对照"):
        assert marker in page
    # 状态页读这三份进程内状态，少一个就是假面板
    for endpoint in ("/metrics", "/admin/usage", "/admin/resilience"):
        assert endpoint in page
    # 指标必须是解析出来的，不能是写死的数字
    assert "parseMetrics" in page
    assert "in_flight" in page

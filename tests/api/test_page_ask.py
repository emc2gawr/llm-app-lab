"""W5-M6：调试页「问答」卡片的静态断言。

页面是字符串常量，没有 DOM、没有构建步骤，所以测试只能断言「关键结构还在」。
这些断言的作用不是证明交互正确（那要浏览器 E2E），而是防止重构页面时
把按钮 / id / 端点 / 拒答分支悄悄删掉——删了就红。
"""

from __future__ import annotations

import pytest

from lab.api.page import INDEX_HTML

ASK_ELEMENT_IDS = (
    "ask-question",
    "ask-topk",
    "ask-mode",
    "ask-rerank",
    "ask-run",
    "ask-new",
    "ask-answer",
    "ask-citations",
    "ask-status",
    "ask-meta",
)


def test_tab_label_mentions_ask() -> None:
    assert ">⑤ 检索与问答（RAG）</button>" in INDEX_HTML


@pytest.mark.parametrize("element_id", ASK_ELEMENT_IDS)
def test_ask_elements_exist(element_id: str) -> None:
    assert f'id="{element_id}"' in INDEX_HTML


def test_ask_card_documents_the_endpoint() -> None:
    assert '③ 问答 <code class="inline">POST /v1/ask</code>' in INDEX_HTML


def test_page_calls_ask_endpoint_with_json_body() -> None:
    assert 'fetch("/v1/ask", {' in INDEX_HTML
    assert 'method: "POST"' in INDEX_HTML
    # body 里必须带这五个字段：少了 session_id 就退化成单轮，少了 mode 就没法对比三种检索
    for field in ("question", "top_k", "mode", "rerank", "session_id"):
        assert f"{field}:" in INDEX_HTML
    assert "session_id: askSessionId || null" in INDEX_HTML


def test_session_id_is_carried_between_turns() -> None:
    assert 'let askSessionId = "";' in INDEX_HTML
    assert "askSessionId = body.session_id || askSessionId;" in INDEX_HTML


def test_new_session_button_resets_state() -> None:
    assert '$("#ask-new").addEventListener("click"' in INDEX_HTML
    # 新会话必须清空会话号，否则「新会话」只是清屏、下一问仍然带历史
    reset_block = INDEX_HTML.split('$("#ask-new").addEventListener("click"', 1)[1]
    assert 'askSessionId = "";' in reset_block.split("});", 1)[0]


def test_abstain_is_rendered_with_reason() -> None:
    assert "body.abstained" in INDEX_HTML
    assert "（拒答）" in INDEX_HTML
    assert "body.reason" in INDEX_HTML


def test_invalid_and_uncited_citations_are_surfaced() -> None:
    assert "body.invalid_citations" in INDEX_HTML
    assert "无效引用" in INDEX_HTML
    assert "body.uncited" in INDEX_HTML
    assert "未被引用" in INDEX_HTML


def test_citations_can_jump_back_to_context() -> None:
    assert "查看同页上下文" in INDEX_HTML
    assert "class='ask-jump' data-quote=" in INDEX_HTML
    # 跳转用「该片段原文重新检索」实现，落在检索卡片里，而不是假装能打开 PDF
    assert '$("#rag-query").value = button.dataset.quote || "";' in INDEX_HTML
    assert "searchChunks();" in INDEX_HTML
    assert 'document.getElementById("panel-rag")' in INDEX_HTML


def test_rewritten_question_is_displayed() -> None:
    assert "body.rewritten_question" in INDEX_HTML
    assert "改写：" in INDEX_HTML


def test_meta_line_reports_usage_and_rerank() -> None:
    assert "body.usage ? body.usage.total_tokens : 0" in INDEX_HTML
    assert "body.rerank.applied" in INDEX_HTML
    assert "body.turn_index" in INDEX_HTML


def test_page_has_no_external_assets() -> None:
    for marker in ('<script src="', '<link rel="stylesheet"', 'href="http'):
        assert marker not in INDEX_HTML

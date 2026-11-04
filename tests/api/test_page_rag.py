"""W4-D6 下半：检索调试页的"契约漂移"测试。

没有前端测试框架，但这页最关键的两个风险都是**纯文本层面**能测的：

1. **契约漂移**：文件选择框的 `accept=".pdf,.docx,..."` 是手写的，后端
   `SUPPORTED_SUFFIXES` 是从 `_PARSERS` 派生的。两边一旦漂移，用户能选中一个
   必然 415 的文件。这里直接拿 `sorted(SUPPORTED_SUFFIXES)` 拼期望值。
2. **接口名漂移**：页面 JS 里的 `fetch("/v1/search")` 和
   `fetch("/v1/documents")` 与路由注册分开写，改名后端就静默失效。

另外顺手守住两条前端硬约束：不引入外部脚本/样式（离线可跑、无第三方 CDN），
以及高亮必须"先切段再转义"（否则等于给自己开 XSS）。
"""

from __future__ import annotations

import pytest

from lab.api.page import INDEX_HTML
from lab.rag.parsing import SUPPORTED_SUFFIXES

#: 页面里的五条 tab。第 5 条是本模块新加的检索调试台。
EXPECTED_TABS = ("chat", "extract", "ops", "m1", "rag")


def test_rag_tab_and_panel_are_present() -> None:
    assert 'data-tab="rag"' in INDEX_HTML
    assert 'id="panel-rag"' in INDEX_HTML
    # 四个老 tab 一个都不能少：这是 W2/W3 的验收演示页，改坏了是回归
    for tab in EXPECTED_TABS:
        assert f'data-tab="{tab}"' in INDEX_HTML
        assert f'id="panel-{tab}"' in INDEX_HTML


@pytest.mark.parametrize(
    "element_id",
    [
        "rag-file",
        "rag-upload",
        "rag-upload-status",
        "rag-upload-result",
        "rag-query",
        "rag-topk",
        "rag-search",
        "rag-search-status",
        "rag-search-meta",
        "rag-hits",
        "rag-clear-upload",
    ],
)
def test_rag_panel_exposes_every_element_id(element_id: str) -> None:
    assert f'id="{element_id}"' in INDEX_HTML


def test_page_calls_the_rag_endpoints() -> None:
    assert 'fetch("/v1/documents", { method: "POST", body: form })' in INDEX_HTML
    assert 'fetch("/v1/search?" + params.toString())' in INDEX_HTML


def test_upload_accept_matches_supported_suffixes() -> None:
    marker = 'id="rag-file" accept="'
    start = INDEX_HTML.index(marker) + len(marker)
    accept = set(INDEX_HTML[start : INDEX_HTML.index('"', start)].split(","))

    # 顺序无所谓（浏览器不关心），但集合必须和后端解析器完全一致，
    # 否则用户能选中一个必然 415 的文件。
    assert accept == set(SUPPORTED_SUFFIXES)


def test_upload_reports_both_created_and_skipped_outcomes() -> None:
    # 201 / 200 的语义差要在页面上说得出来，否则"重复上传为什么没报错"会变成 bug 报告
    assert "首次入库 201" in INDEX_HTML
    assert "已存在，跳过 200" in INDEX_HTML


def test_page_has_no_external_resources() -> None:
    # 离线可跑：不引外部 CDN 的脚本/样式/字体（内联 favicon 的 data URI 不算）
    assert '<script src="' not in INDEX_HTML
    assert '<link rel="stylesheet"' not in INDEX_HTML
    assert 'href="http' not in INDEX_HTML


def test_highlight_escapes_before_joining_mark_tags() -> None:
    text = INDEX_HTML

    # 先切段再逐段 esc，最后才拼 <mark>：这两个调用出现在同一个函数里
    assert "function highlightHit(text, query)" in text
    segment_escape = 'html += esc(source.slice(from, at)) + "<mark>" + esc(source.slice(at, at + needle.length)) + "</mark>";'
    assert segment_escape in text


def test_score_is_derived_from_distance_in_the_js() -> None:
    # 前端只展示 score/distance 的文本，不做计算；但两个字段都要渲染出来
    assert "score " in INDEX_HTML and "distance " in INDEX_HTML
    assert "Number(hit.score).toFixed(3)" in INDEX_HTML
    # 纯 BM25 命中没有 distance：页面必须能显示「—」而不是 NaN
    assert 'hit.distance == null ? "—" : Number(hit.distance).toFixed(4)' in INDEX_HTML
    assert 'id="rag-mode"' in INDEX_HTML
    assert 'value="hybrid"' in INDEX_HTML

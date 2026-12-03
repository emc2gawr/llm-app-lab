"""W5-D4：`POST /v1/ask` 的 HTTP 契约（依赖全部替身，不连库不联网）。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lab.api.deps import get_client
from lab.api.main import create_app
from lab.api.rag_deps import (
    get_embedder,
    get_history_loader,
    get_hybrid_searcher,
    get_rag_session,
    get_reranker,
    get_rewriter,
    get_turn_writer,
)
from lab.core.cost import Usage
from lab.providers.base import LLMResponse
from lab.rag.conversation import DialogueTurn
from lab.rag.hybrid import HybridHit
from lab.rag.rerank.pipeline import RerankOutcome

_DIM = 4
_DOC = uuid.UUID("11111111-2222-3333-4444-555555555555")


class _FakeEmbedder:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    @property
    def dim(self) -> int:
        return _DIM

    @property
    def model(self) -> str:
        return "fake-embedding"

    @property
    def provider(self) -> str:
        return "local"

    @property
    def api_calls(self) -> int:
        return len(self.calls)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[0.5] * _DIM for _ in texts]


class _FakeSession:
    async def commit(self) -> None:  # pragma: no cover - 问答不需要提交
        return None


class _FakeLLM:
    """同步假客户端：`answer_from_hits` 是同步函数，不能塞 async 的替身。"""

    def __init__(self, content: str) -> None:
        self.calls: list[dict[str, Any]] = []
        self._content = content

    def complete(
        self,
        messages: Any,
        *,
        temperature: float,
        max_tokens: int | None = None,
        model: str | None = None,
    ) -> LLMResponse:
        self.calls.append({"temperature": temperature, "max_tokens": max_tokens, "model": model})
        return LLMResponse(
            content=self._content,
            model="deepseek-flash",
            provider="deepseek",
            usage=Usage(prompt_tokens=120, completion_tokens=30),
            cost_usd=0.0002,
            latency_ms=500,
        )


def _hit(chunk_id: int, *, distance: float | None = 0.3) -> HybridHit:
    return HybridHit(
        chunk_id=chunk_id,
        document_id=_DOC,
        filename="pbc-2026q2.pdf",
        doc_type="pdf",
        page=chunk_id + 4,
        section="2 货币政策操作",
        kind="text",
        content=f"第 {chunk_id} 段：央行通过公开市场操作投放流动性。",
        score=0.02,
        distance=distance,
    )


class _Harness:
    def __init__(
        self,
        *,
        answer: str = "央行通过公开市场操作投放流动性[1]。",
        hits: list[HybridHit] | None = None,
        rerank_applied: bool = True,
    ) -> None:
        self.embedder = _FakeEmbedder()
        self.llm = _FakeLLM(answer)
        self.reranker_calls: list[dict[str, Any]] = []
        self.searches: list[dict[str, Any]] = []
        base_hits = hits if hits is not None else [_hit(1), _hit(2)]
        app = create_app()
        session = _FakeSession()

        async def _session_override() -> AsyncIterator[_FakeSession]:
            yield session

        async def _hybrid(
            sess: object, vector: Sequence[float], text: str, *, top_k: int, mode: str
        ) -> list[HybridHit]:
            self.searches.append({"top_k": top_k, "mode": mode, "text": text})
            return list(base_hits)

        async def _reranker(
            query: str, candidates: Sequence[Any], *, top_n: int
        ) -> RerankOutcome[HybridHit]:
            self.reranker_calls.append({"top_n": top_n, "count": len(list(candidates))})
            return RerankOutcome(
                hits=list(base_hits)[:top_n],
                applied=rerank_applied,
                candidates=len(base_hits),
                took_ms=12.5,
                tokens=48,
                overlap=0.5,
            )

        app.dependency_overrides[get_rag_session] = _session_override
        app.dependency_overrides[get_embedder] = lambda: self.embedder
        app.dependency_overrides[get_hybrid_searcher] = lambda: _hybrid
        app.dependency_overrides[get_reranker] = lambda: _reranker

        async def _history(sess: object, session_id: str, *, limit: int) -> list[DialogueTurn]:
            return []

        async def _rewriter(question: str, turns: Sequence[DialogueTurn]) -> object | None:
            return None

        async def _writer(
            sess: object,
            *,
            session_id: str,
            question: str,
            answer: str,
            citations: list[dict[str, Any]],
            rewritten_question: str | None,
            abstained: bool,
            intent: str,
        ) -> int:
            return 0

        app.dependency_overrides[get_client] = lambda: self.llm
        app.dependency_overrides[get_history_loader] = lambda: _history
        app.dependency_overrides[get_rewriter] = lambda: _rewriter
        app.dependency_overrides[get_turn_writer] = lambda: _writer
        self.client = TestClient(app)


def test_ask_returns_answer_with_citations() -> None:
    harness = _Harness()

    response = harness.client.post("/v1/ask", json={"question": "央行怎么看待流动性投放"})

    assert response.status_code == 200
    body = response.json()
    assert body["abstained"] is False
    assert body["answer"].endswith("[1]。")
    assert len(body["citations"]) == 1
    citation = body["citations"][0]
    assert citation["index"] == 1
    assert citation["filename"] == "pbc-2026q2.pdf"
    assert citation["page"] == 5
    assert citation["section"] == "2 货币政策操作"
    assert citation["quote"].startswith("第 1 段")
    assert body["usage"]["total_tokens"] == 150
    assert body["provider"] == "deepseek"
    assert body["mode"] == "hybrid"
    assert body["rerank"]["applied"] is True
    assert body["took_ms"] >= 0
    # 精排候选池用的是配置里的 rerank_candidates（20），不是 top_k
    assert harness.searches[0]["top_k"] == 20
    assert harness.reranker_calls[0]["top_n"] == 5


def test_ask_flags_self_declared_no_evidence_without_changing_abstained() -> None:
    """第二拒答信号：模型真被调了（abstained=False），但正文自陈没有依据。

    这两个字段不能合并 —— `abstained` 的契约是"没调模型"，
    把这一轮标成 abstained 会让 usage 记成 0，账就错了。
    """
    harness = _Harness(answer="知识库里没有找到足够依据。资料只给了 2025 年数据 [1]。")

    body = harness.client.post("/v1/ask", json={"question": "问"}).json()

    assert body["no_evidence"] is True
    assert body["abstained"] is False
    assert body["provider"] == "deepseek"
    assert len(body["citations"]) == 1


def test_ask_no_evidence_false_for_normal_answer() -> None:
    harness = _Harness(answer="央行通过公开市场操作投放流动性[1]。")

    body = harness.client.post("/v1/ask", json={"question": "问"}).json()

    assert body["no_evidence"] is False


def test_ask_backend_abstain_never_sets_no_evidence() -> None:
    """后端阈值拒答时模型根本没调，正文是固定文案，不该再叠一个信号。"""
    harness = _Harness(hits=[_hit(1, distance=0.87), _hit(2, distance=0.91)])

    body = harness.client.post("/v1/ask", json={"question": "知识库里没有的问题"}).json()

    assert body["abstained"] is True
    assert body["no_evidence"] is False


def test_ask_reports_invalid_citations() -> None:
    harness = _Harness(answer="有依据[1]，也有乱指[99]。")

    body = harness.client.post("/v1/ask", json={"question": "问"}).json()

    assert body["invalid_citations"] == [99]
    assert [item["index"] for item in body["citations"]] == [1]


def test_ask_marks_uncited_answer() -> None:
    harness = _Harness(answer="一段没有任何标注的回答。")

    body = harness.client.post("/v1/ask", json={"question": "问"}).json()

    assert body["uncited"] is True
    assert body["citations"] == []


def test_ask_abstains_without_calling_model() -> None:
    harness = _Harness(hits=[_hit(1, distance=0.87), _hit(2, distance=0.91)])

    response = harness.client.post("/v1/ask", json={"question": "知识库里没有的问题"})

    assert response.status_code == 200
    body = response.json()
    assert body["abstained"] is True
    assert "0.870" in body["reason"]
    assert body["provider"] == "none"
    assert body["usage"]["total_tokens"] == 0
    assert body["citations"] == []
    assert harness.llm.calls == []


def test_ask_bm25_mode_skips_embedding_and_does_not_abstain_on_missing_distance() -> None:
    harness = _Harness(hits=[_hit(1, distance=None)])

    body = harness.client.post(
        "/v1/ask", json={"question": "货币政策操作框架", "mode": "bm25"}
    ).json()

    assert harness.embedder.calls == []
    assert body["mode"] == "bm25"
    assert body["abstained"] is False
    assert body["citations"][0]["distance"] is None


def test_ask_with_rerank_false_skips_reranker_and_uses_top_k_pool() -> None:
    harness = _Harness()

    body = harness.client.post(
        "/v1/ask", json={"question": "问", "rerank": False, "top_k": 3}
    ).json()

    assert harness.reranker_calls == []
    assert body["rerank"] is None
    assert harness.searches[0]["top_k"] == 3


def test_ask_rejects_bad_payloads() -> None:
    harness = _Harness()

    assert harness.client.post("/v1/ask", json={"question": ""}).status_code == 422
    assert harness.client.post("/v1/ask", json={"question": "q", "top_k": 21}).status_code == 422
    assert (
        harness.client.post("/v1/ask", json={"question": "q", "mode": "keyword"}).status_code == 422
    )


def test_ask_is_registered_in_openapi() -> None:
    harness = _Harness()

    schema = harness.client.get("/openapi.json").json()

    assert "post" in schema["paths"]["/v1/ask"]


@pytest.mark.parametrize("answer", ["答案[2]", "答案[1][2]"])
def test_ask_keeps_citation_order_as_first_appearance(answer: str) -> None:
    harness = _Harness(answer=answer)

    body = harness.client.post("/v1/ask", json={"question": "问"}).json()

    indices = [item["index"] for item in body["citations"]]
    assert indices == sorted(set(indices), key=indices.index)
    assert indices[0] == int(answer[answer.index("[") + 1])


# ---------------------------------------------------------------------------
# W6.5 补 3：生成段可选模型
# ---------------------------------------------------------------------------


def test_ask_passes_requested_model_to_client() -> None:
    """请求里带 model 就必须原样交给客户端。

    缺失这条断言的后果在别处已经发生过一次：`ChatCompletionRequest.model`
    曾经被静默丢弃，前端选了模型、后端照旧用默认的，界面上看不出任何异常。
    """
    harness = _Harness()

    harness.client.post("/v1/ask", json={"question": "问", "model": "acme/gpt-4o-mini"})

    assert harness.llm.calls[-1]["model"] == "acme/gpt-4o-mini"


def test_ask_without_model_sends_none() -> None:
    """不传 model 时传 None（而不是空串）—— 空串在客户端会走另一条分支。"""
    harness = _Harness()

    harness.client.post("/v1/ask", json={"question": "问"})

    assert harness.llm.calls[-1]["model"] is None


def test_ask_echoes_real_embedding_model_not_configured_one() -> None:
    """检索段的模型名必须来自 embedder 对象。

    配置里的 `embedding_model` 是 DashScope 的默认值；`EMBEDDING_PROVIDER=local`
    时真正干活的是 `local_embedding_model`，照着配置回显会长期显示一个
    从来没被调用过的名字 —— 这正是本次要修的 bug。
    """
    harness = _Harness()

    body = harness.client.post("/v1/ask", json={"question": "问"}).json()

    assert body["embedding_model"] == "fake-embedding"


def test_ask_bm25_has_no_embedding_model() -> None:
    """bm25 不向量化，回一个模型名就是在说谎。"""
    harness = _Harness()

    body = harness.client.post(
        "/v1/ask", json={"question": "问", "mode": "bm25", "rerank": False}
    ).json()

    assert body["embedding_model"] is None
    assert body["mode"] == "bm25"


def test_ask_greeting_has_no_embedding_model() -> None:
    """寒暄连检索都不做，同样没有 embedding 模型。"""
    harness = _Harness()

    body = harness.client.post("/v1/ask", json={"question": "你好"}).json()

    assert body["intent"] == "chat"
    assert body["embedding_model"] is None
    # 寒暄分支没有真调模型，回显的是请求里带来的模型名（这次没带，所以是空串）
    assert body["model"] == ""


def test_ask_returns_502_when_model_keeps_returning_nothing() -> None:
    """推理模型把额度烧在思考上时不能回 200 空答案（前端会误显示成「依据不足」）。"""
    harness = _Harness(answer="")

    response = harness.client.post("/v1/ask", json={"question": "两筒间的电势差"})

    assert response.status_code == 502
    body = response.json()
    assert body["error"]["code"] == "empty_answer"
    assert "没有返回答案正文" in body["error"]["message"]
    # 空答案按额度逐次放大重试：800 → 1600 → 4096
    assert [call["max_tokens"] for call in harness.llm.calls] == [800, 1600, 4096]

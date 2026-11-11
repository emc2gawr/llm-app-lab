"""W5-D5：`POST /v1/ask` 的多轮行为（依赖全部替身，不连库不联网）。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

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
from lab.rag.rewrite import RewriteOutcome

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
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


class _FakeLLM:
    def __init__(self, content: str = "依据资料[1]。") -> None:
        self.calls = 0
        self._content = content

    def complete(
        self,
        messages: Any,
        *,
        temperature: float,
        max_tokens: int | None = None,
        model: str | None = None,
    ) -> LLMResponse:
        self.calls += 1
        return LLMResponse(
            content=self._content,
            model="deepseek-flash",
            provider="deepseek",
            usage=Usage(prompt_tokens=100, completion_tokens=20),
            cost_usd=0.0001,
            latency_ms=300,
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


def _turn(index: int) -> DialogueTurn:
    return DialogueTurn(
        question=f"第 {index} 个问题", answer=f"第 {index} 个回答", citations=[], turn_index=index
    )


class _Harness:
    def __init__(
        self,
        *,
        turns: list[DialogueTurn] | None = None,
        rewrite: RewriteOutcome | None = None,
        hits: list[HybridHit] | None = None,
        answer: str = "依据资料[1]。",
        next_index: int = 0,
    ) -> None:
        self.embedder = _FakeEmbedder()
        self.llm = _FakeLLM(answer)
        self.session = _FakeSession()
        self.history_calls: list[dict[str, Any]] = []
        self.writer_calls: list[dict[str, Any]] = []
        self.searches: list[dict[str, Any]] = []
        base_hits = hits if hits is not None else [_hit(1), _hit(2)]
        history = turns if turns is not None else []
        self._rewrite = rewrite
        self._next_index = next_index

        app = create_app()

        async def _session_override() -> AsyncIterator[_FakeSession]:
            yield self.session

        async def _hybrid(
            sess: object, vector: Sequence[float], text: str, *, top_k: int, mode: str
        ) -> list[HybridHit]:
            self.searches.append({"text": text, "top_k": top_k, "mode": mode})
            return list(base_hits)

        async def _reranker(
            query: str, candidates: Sequence[Any], *, top_n: int
        ) -> RerankOutcome[HybridHit]:
            return RerankOutcome(
                hits=list(base_hits)[:top_n],
                applied=True,
                candidates=len(base_hits),
                took_ms=12.5,
                tokens=48,
                overlap=0.5,
            )

        async def _history(sess: object, session_id: str, *, limit: int) -> list[DialogueTurn]:
            self.history_calls.append({"session_id": session_id, "limit": limit})
            return list(history)

        async def _rewriter(question: str, turns: Sequence[DialogueTurn]) -> RewriteOutcome | None:
            return self._rewrite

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
            self.writer_calls.append(
                {
                    "session_id": session_id,
                    "question": question,
                    "answer": answer,
                    "citations": citations,
                    "rewritten_question": rewritten_question,
                    "abstained": abstained,
                    "intent": intent,
                }
            )
            return self._next_index

        app.dependency_overrides[get_rag_session] = _session_override
        app.dependency_overrides[get_embedder] = lambda: self.embedder
        app.dependency_overrides[get_hybrid_searcher] = lambda: _hybrid
        app.dependency_overrides[get_reranker] = lambda: _reranker
        app.dependency_overrides[get_client] = lambda: self.llm
        app.dependency_overrides[get_history_loader] = lambda: _history
        app.dependency_overrides[get_rewriter] = lambda: _rewriter
        app.dependency_overrides[get_turn_writer] = lambda: _writer
        self.client = TestClient(app)


def test_new_session_generates_session_id_and_writes_turn() -> None:
    harness = _Harness(next_index=0)

    body = harness.client.post("/v1/ask", json={"question": "央行怎么看待流动性投放"}).json()

    assert body["session_id"]
    assert body["turn_index"] == 0
    assert body["intent"] == "knowledge"
    assert body["rewritten_question"] is None
    # 没带 session_id 就不查历史（省一次 IO）
    assert harness.history_calls == []
    assert harness.writer_calls[0]["session_id"] == body["session_id"]
    assert harness.writer_calls[0]["abstained"] is False
    assert harness.session.commits == 1


def test_existing_session_loads_history_with_configured_limit() -> None:
    harness = _Harness(turns=[_turn(0), _turn(1)])

    body = harness.client.post(
        "/v1/ask", json={"question": "货币政策操作框架是什么", "session_id": "s-42"}
    ).json()

    assert body["session_id"] == "s-42"
    assert harness.history_calls == [{"session_id": "s-42", "limit": 3}]
    # 不指代的完整问题不改写
    assert body["rewritten_question"] is None
    assert harness.searches[0]["text"] == "货币政策操作框架是什么"


def test_rewritten_question_is_used_for_retrieval() -> None:
    rewrite = RewriteOutcome(
        question="那第二点呢",
        rewritten="货币政策操作框架里的第二点是什么",
        applied=True,
        reason=None,
        took_ms=210.0,
        tokens=96,
    )
    harness = _Harness(turns=[_turn(0)], rewrite=rewrite)

    body = harness.client.post(
        "/v1/ask", json={"question": "那第二点呢", "session_id": "s-1"}
    ).json()

    assert body["rewritten_question"] == "货币政策操作框架里的第二点是什么"
    assert harness.searches[0]["text"] == "货币政策操作框架里的第二点是什么"
    # 落库时也要留下改写结果，方便 badcase 复盘
    assert harness.writer_calls[0]["rewritten_question"] == "货币政策操作框架里的第二点是什么"
    # 响应里的 question 仍是用户原话
    assert body["question"] == "那第二点呢"


def test_skip_rewrite_keeps_original_question() -> None:
    rewrite = RewriteOutcome(
        question="那第二点呢",
        rewritten="那第二点呢",
        applied=False,
        reason="问题自带足够信息，不需要改写",
        took_ms=0.0,
    )
    harness = _Harness(turns=[_turn(0)], rewrite=rewrite)

    body = harness.client.post(
        "/v1/ask", json={"question": "那第二点呢", "session_id": "s-1"}
    ).json()

    assert body["rewritten_question"] is None
    assert harness.searches[0]["text"] == "那第二点呢"
    assert harness.writer_calls[0]["rewritten_question"] is None


def test_chitchat_short_circuits_retrieval() -> None:
    harness = _Harness()

    body = harness.client.post("/v1/ask", json={"question": "你好"}).json()

    assert body["intent"] == "chat"
    assert body["provider"] == "none"
    assert body["citations"] == []
    assert harness.searches == []
    assert harness.embedder.calls == []
    assert harness.llm.calls == 0
    assert harness.writer_calls == []


def test_abstain_path_records_turn_as_abstained() -> None:
    harness = _Harness(hits=[_hit(1, distance=0.88)], next_index=2)

    body = harness.client.post(
        "/v1/ask", json={"question": "今天北京天气怎么样", "session_id": "s-9"}
    ).json()

    assert body["abstained"] is True
    assert body["turn_index"] == 2
    assert harness.writer_calls[0]["abstained"] is True
    assert harness.writer_calls[0]["citations"] == []
    assert harness.llm.calls == 0
    assert harness.session.commits == 1


def test_answer_path_stores_citation_snapshot() -> None:
    harness = _Harness(next_index=3)

    body = harness.client.post(
        "/v1/ask", json={"question": "央行怎么看待流动性投放", "session_id": "s-3"}
    ).json()

    assert body["turn_index"] == 3
    snapshot = harness.writer_calls[0]["citations"]
    assert snapshot[0]["chunk_id"] == 1
    assert snapshot[0]["filename"] == "pbc-2026q2.pdf"
    assert snapshot[0]["page"] == 5
    assert isinstance(snapshot[0]["document_id"], str)

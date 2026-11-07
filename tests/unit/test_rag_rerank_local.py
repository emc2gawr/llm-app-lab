"""W6-D5：本地 reranker 实现的单测（不依赖真实 LM Studio）。"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from lab.rag.errors import RerankError
from lab.rag.rerank.local import LocalRerankClient, _score_from_choice


class TestLocalRerankScoring:
    """本地 reranker 的打分逻辑（不需要真的起 LM Studio）。"""

    @staticmethod
    def _entry(token: str, logprob: float) -> dict[str, Any]:
        return {"token": token, "logprob": logprob, "bytes": list(token.encode())}

    def test_case_variants_of_yes_are_summed_not_overwritten(self) -> None:
        """`yes` / `Yes` / `YES` 是不同 token，概率必须相加。

        这是第一版最严重的 bug：用字典折叠导致后写的覆盖先写的，
        `P(yes)` 从 0.9838 被覆盖成 0.2，把正确答案排到第 2。
        """
        entries = [
            self._entry("yes", math.log(0.5)),
            self._entry("Yes", math.log(0.3)),
            self._entry("YES", math.log(0.1)),
            self._entry("no", math.log(0.05)),
        ]
        choice = {"logprobs": {"content": [{"top_logprobs": entries}]}}
        score = _score_from_choice(choice)
        # p_yes = 0.9, p_no = 0.05 → 0.9 / 0.95
        assert score == pytest.approx(0.9 / 0.95)

    def test_score_is_normalized_between_zero_and_one(self) -> None:
        entries = [self._entry("yes", math.log(1.0)), self._entry("no", math.log(1.0))]
        choice = {"logprobs": {"content": [{"top_logprobs": entries}]}}
        assert _score_from_choice(choice) == pytest.approx(0.5)

    def test_missing_logprobs_explains_reasoning_switch(self) -> None:
        """4b 开 reasoning 时 logprobs 为 null —— 错误信息必须指向这个原因。"""
        with pytest.raises(RerankError, match="关掉 reasoning"):
            _score_from_choice({"logprobs": None, "message": {"content": ""}})

    def test_unknown_token_yields_zero_instead_of_crashing(self) -> None:
        """模型既没说 yes 也没说 no：返回 0，让整批还能排序。"""
        entries = [self._entry("maybe", math.log(0.9))]
        choice = {"logprobs": {"content": [{"top_logprobs": entries}]}}
        assert _score_from_choice(choice) == 0.0


class TestLocalRerankClientAgainstFakeTransport:
    """请求构造与排序结果。"""

    @staticmethod
    def _client(handler: Callable[[httpx.Request], httpx.Response]) -> LocalRerankClient:
        return LocalRerankClient(
            base_url="http://127.0.0.1:1234/v1",
            model="qwen.qwen3-reranker-4b",
            transport=httpx.MockTransport(handler),
        )

    @staticmethod
    def _response(score_tokens: tuple[float, float]) -> httpx.Response:
        p_yes, p_no = score_tokens
        entries = [
            {"token": "yes", "logprob": math.log(p_yes) if p_yes > 0 else -50.0},
            {"token": "no", "logprob": math.log(p_no) if p_no > 0 else -50.0},
        ]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "logprobs": {"content": [{"top_logprobs": entries}]},
                        "message": {"content": "yes"},
                    }
                ]
            },
        )

    async def test_scores_follow_document_order_and_sort_descending(self) -> None:
        """返回的必须是**原始下标**，按分数降序。"""

        scores = iter([(0.1, 0.9), (0.95, 0.05), (0.5, 0.5)])

        def handler(request: httpx.Request) -> httpx.Response:
            return self._response(next(scores))

        client = self._client(handler)
        ranked = await client.rerank("q", ["a", "b", "c"], top_n=None)
        # b(0.95) > c(0.5) > a(0.1)
        assert [index for index, _ in ranked] == [1, 2, 0]

    async def test_top_n_truncates(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return self._response((0.9, 0.1))

        client = self._client(handler)
        ranked = await client.rerank("q", ["a", "b"], top_n=1)
        assert len(ranked) == 1

    async def test_empty_documents_short_circuits(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("不该发请求")

        client = self._client(handler)
        assert await client.rerank("q", []) == []
        assert client.calls == 0

    async def test_request_disables_thinking(self) -> None:
        """必须请求关掉 reasoning，否则 4b 返回 logprobs=null。"""
        captured: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured.update(json.loads(request.content))
            return self._response((0.9, 0.1))

        client = self._client(handler)
        await client.rerank("q", ["a"])
        assert captured["chat_template_kwargs"] == {"enable_thinking": False}
        assert captured["logprobs"] is True
        assert captured["top_logprobs"] == 20
        assert captured["max_tokens"] == 1
        assert captured["temperature"] == 0.0

    async def test_http_error_carries_base_url_in_message(self) -> None:
        """连接不上时错误信息要带 base_url，否则用户不知道去哪查。"""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, text="model not found")

        client = self._client(handler)
        with pytest.raises(RerankError, match="127.0.0.1:1234"):
            await client.rerank("q", ["a"])

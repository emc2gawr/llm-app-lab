"""W5-D5 冒烟：真库 + 真模型跑三轮对话，验证"追问能答对"。

为什么要自己灌一份样本：`db_smoke` 清过库、`api_smoke` 灌的是 hash 向量，
真实查询向量和 hash 向量的余弦距离在 0.9 附近，会让拒答分支把所有问题都判成"知识库里没有"。
所以这里挑一份真实 PDF，用**真实 embedder** 灌进去，问完再删掉。

三轮的验收点：
1. 首问：作答 + 有引用，`session_id` 回传，`turn_index=0`；
2. 追问「那第二点呢」：检索用的是**改写后**的问题（`rewritten_question` 非空）；
3. 无关问题：拒答（`abstained=true`），且这一轮也落库（`turn_index` 递增、`abstained=true`）。

跑法见 `scripts/multiturn_smoke.sh`（需要 `.env` 里的真 DeepSeek / DashScope key）。
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import delete, select

from lab.core.config import get_settings
from lab.db.models import Conversation, Document
from lab.db.session import dispose_engine, get_sessionmaker
from lab.rag.embedding.dashscope import make_embedder
from lab.rag.indexing import file_content_hash, index_document

CORPUS = Path("/mnt/e/learn/_corpus/pdf/en/arxiv-2004.04906-dense-passage-retrieval.pdf")
BASE_URL = os.environ.get("ASK_BASE_URL", "http://127.0.0.1:8104")
ROUNDS_TIMEOUT = 120.0


def _fail(message: str) -> None:
    print(f"!! {message}")
    sys.exit(1)


async def _seed() -> tuple[str, int]:
    """用真实 embedder 灌一份样本，返回 (文件 hash, 切片数)。"""
    if not CORPUS.is_file():
        _fail(f"语料不存在：{CORPUS}")
    settings = get_settings()
    document_hash = file_content_hash(CORPUS)
    embedder = make_embedder(settings)
    factory = get_sessionmaker()
    async with factory() as session:
        await session.execute(delete(Document).where(Document.content_hash == document_hash))
        await session.commit()
        async with session.begin():
            stats = await index_document(session, CORPUS, embedder=embedder, settings=settings)
    print(f"   样本入库：{CORPUS.name} {stats.page_count} 页 / {stats.chunk_count} 切片")
    return document_hash, stats.chunk_count


async def _cleanup(document_hash: str, session_ids: list[str]) -> None:
    """删掉样本文档与本次会话（否则会污染后续实验的库）。"""
    factory = get_sessionmaker()
    async with factory() as session:
        await session.execute(delete(Document).where(Document.content_hash == document_hash))
        if session_ids:
            await session.execute(
                delete(Conversation).where(Conversation.session_id.in_(session_ids))
            )
        await session.commit()


async def _ask(client: httpx.AsyncClient, question: str, session_id: str | None) -> dict[str, Any]:
    payload: dict[str, Any] = {"question": question, "top_k": 3}
    if session_id is not None:
        payload["session_id"] = session_id
    response = await client.post("/v1/ask", json=payload, timeout=ROUNDS_TIMEOUT)
    if response.status_code != 200:
        _fail(f"HTTP {response.status_code}：{response.text[:300]}")
    body: dict[str, Any] = response.json()
    return body


async def _count_turns(session_id: str) -> int:
    factory = get_sessionmaker()
    async with factory() as session:
        result = await session.execute(
            select(Conversation.turn_index)
            .where(Conversation.session_id == session_id)
            .order_by(Conversation.turn_index)
        )
        return len(list(result.scalars()))


async def main() -> int:
    """三轮对话 + 落库校验。"""
    document_hash, chunks = await _seed()
    if chunks <= 0:
        _fail("样本没有切出任何切片")

    session_ids: list[str] = []
    try:
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=ROUNDS_TIMEOUT) as client:
            print("[1/3] 首问：稠密段落检索怎么做的？")
            first = await _ask(client, "稠密段落检索是怎么做的？", None)
            session_id = first["session_id"]
            session_ids.append(session_id)
            if first["abstained"]:
                _fail(f"首问被拒答：{first['reason']}")
            if not first["citations"]:
                _fail("首问没有任何引用")
            if first["turn_index"] != 0:
                _fail(f"首问 turn_index 应为 0，实际 {first['turn_index']}")
            if first["intent"] != "knowledge":
                _fail(f"首问 intent 应为 knowledge，实际 {first['intent']}")
            print(
                f"     session={session_id} 引用 {len(first['citations'])} 条"
                f" / tokens={first['usage']['total_tokens']} / {first['took_ms']}ms"
            )
            print(
                f"     首条引用：{first['citations'][0]['filename']} "
                f"p{first['citations'][0]['page']}"
            )

            print("[2/3] 追问：那第二点呢？")
            second = await _ask(client, "那第二点呢？", session_id)
            if second["abstained"]:
                _fail(f"追问被拒答：{second['reason']}")
            if not second["rewritten_question"]:
                _fail("追问没有触发改写（rewritten_question 为空）")
            if second["turn_index"] != 1:
                _fail(f"追问 turn_index 应为 1，实际 {second['turn_index']}")
            print(f"     改写后的问题：{second['rewritten_question']}")
            print(
                f"     引用 {len(second['citations'])} 条 / tokens={second['usage']['total_tokens']}"
            )

            print("[3/3] 无关问题：今天北京天气怎么样？")
            third = await _ask(client, "今天北京天气怎么样？", session_id)
            if not third["abstained"]:
                _fail("无关问题没有拒答")
            if third["turn_index"] != 2:
                _fail(f"第三轮 turn_index 应为 2，实际 {third['turn_index']}")
            print(f"     拒答原因：{third['reason']}")

        turns = await _count_turns(session_id)
        if turns != 3:
            _fail(f"conversations 应有 3 轮，实际 {turns} 行")
        print(f"   落库校验：conversations 里 {turns} 轮（含 1 轮拒答）")
    finally:
        await _cleanup(document_hash, session_ids)
        await dispose_engine()

    print("MULTITURN SMOKE OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

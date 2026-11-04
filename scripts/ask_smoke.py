"""W5-D4 冒烟：真向量 + 真模型，验 `/v1/ask` 的端到端链路（不进 CI）。

为什么不放 CI：它要真调 DashScope embedding 与 DeepSeek 生成（花钱、要网络）。
CI 保证"逻辑对"（`tests/api/test_api_ask.py` 全用替身），这里保证"真环境能通"。

为什么自己灌一份再用：冒烟不能依赖"库里恰好有真实向量"——`db_smoke` / `api_smoke`
都会清库或灌 hash 向量，前者让检索空手而归，后者让真实查询向量和 hash 向量对不上
（余弦距离 0.94，直接触发拒答）。所以这里固定挑一份小 PDF，用真实 embedder 灌进去，
问完再删掉，结果可重复。
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import delete

from lab.core.config import get_settings
from lab.db.models import Document
from lab.db.session import dispose_engine, get_sessionmaker
from lab.rag.embedding.dashscope import make_embedder
from lab.rag.indexing import file_content_hash, index_document

BASE_URL = os.environ.get("TEST_BASE_URL", "http://127.0.0.1:8103")
SAMPLE = Path("/mnt/e/learn/_corpus/pdf/en/arxiv-2004.04906-dense-passage-retrieval.pdf")
ANSWERABLE = "稠密段落检索是怎么做的"
UNRELATED = "今天北京天气怎么样"


async def _prepare_sample() -> tuple[str, str]:
    """灌一份真实向量的样本文档，返回 (文件内容哈希, 展示用文件名)。"""
    digest = file_content_hash(SAMPLE)
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as session:
        await session.execute(delete(Document).where(Document.content_hash == digest))
        await session.commit()
    async with sessionmaker() as session:
        async with session.begin():
            stats = await index_document(session, SAMPLE, embedder=make_embedder(get_settings()))
    if stats.skipped or stats.document_id is None:
        raise RuntimeError(f"样本文档没能重新入库：skipped={stats.skipped}")
    print(
        f"    样本已入库：{SAMPLE.name} · {stats.page_count} 页 / {stats.chunk_count} 切片"
        f" · 新算 {stats.embedded_count} 条向量 · {stats.elapsed_ms}ms"
    )
    return digest, SAMPLE.name


async def _cleanup(digest: str) -> None:
    sessionmaker = get_sessionmaker()
    async with sessionmaker() as session:
        async with session.begin():
            await session.execute(delete(Document).where(Document.content_hash == digest))
    await dispose_engine()


def _check_answerable(body: dict[str, Any], filename: str) -> list[str]:
    problems: list[str] = []
    if body["abstained"]:
        return [f"可答的问题被拒答了：{body.get('reason')}"]
    if not body["citations"]:
        return ["答案没有解析出任何引用（模型没标 [n]，或标注越界）"]
    answer = body["answer"]
    for citation in body["citations"]:
        marker = f"[{citation['index']}]"
        if marker not in answer:
            problems.append(f"引用 {marker} 在答案里找不到")
        if citation["page"] < 1:
            problems.append(f"引用 {marker} 页码非法：{citation['page']}")
        if not citation["quote"]:
            problems.append(f"引用 {marker} 缺原文片段")
    if not any(citation["filename"] == filename for citation in body["citations"]):
        problems.append(f"引用里没有样本文件 {filename}（答到了别的文档上）")
    usage = body["usage"]
    if usage["total_tokens"] <= 0:
        problems.append("usage.total_tokens 为 0（模型用量没被记下来）")
    if body["took_ms"] <= 0:
        problems.append("took_ms 为 0")
    return problems


async def main() -> int:
    print(f"打 {BASE_URL} 的 /v1/ask")
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=180.0) as client:
        health = await client.get("/healthz")
        if health.status_code != 200:
            print(f"!! 服务没起来：/healthz -> {health.status_code}")
            return 1

        print("[0] 准备样本（真实 embedding，约 6 次 API 调用）")
        digest, filename = await _prepare_sample()

        try:
            started = time.perf_counter()
            response = await client.post("/v1/ask", json={"question": ANSWERABLE})
            body = response.json()
            print(f"\n[1] {ANSWERABLE}")
            print(
                f"    状态 {response.status_code} · 拒答={body['abstained']}"
                f" · 引用 {len(body['citations'])} 条 · 端到端 {body['took_ms']}ms"
                f"（HTTP 往返 {round((time.perf_counter() - started) * 1000, 1)}ms）"
            )
            print(f"    答案：{body['answer'][:120]}")
            usage = body["usage"]
            print(
                f"    tokens {usage['total_tokens']} · 成本 ${usage['cost_usd']}"
                f" · model={body['model']} provider={body['provider']}"
            )
            if body.get("rerank"):
                rerank = body["rerank"]
                print(
                    f"    rerank applied={rerank['applied']} candidates={rerank['candidates']}"
                    f" {rerank['took_ms']}ms {rerank['tokens']}tok 重合={rerank['overlap']}"
                )
            for citation in body["citations"]:
                print(
                    f"    [{citation['index']}] {citation['filename']} p{citation['page']}"
                    f" · {citation['quote'][:48]}…"
                )
            problems = _check_answerable(body, filename)

            response2 = await client.post("/v1/ask", json={"question": UNRELATED})
            body2 = response2.json()
            print(f"\n[2] {UNRELATED}（无关问题，看拒答是否生效）")
            print(
                f"    状态 {response2.status_code} · 拒答={body2['abstained']}"
                f" · reason={body2['reason']} · 引用 {len(body2['citations'])} 条"
            )
            if not body2["abstained"] and not body2["citations"]:
                print("    ⚠ 没拒答也没有引用（uncited），阈值可以再收紧")

            if problems:
                print("\n!! 检查失败：")
                for problem in problems:
                    print(f"    - {problem}")
                return 1
        finally:
            print("\n[3] 清理样本文档")
            await _cleanup(digest)

    print("\nASK SMOKE OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

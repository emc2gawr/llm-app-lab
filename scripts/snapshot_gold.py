"""把 D1 评测集的 gold 切片正文快照下来。

为什么必须先快照：D4 要换 chunk_size 重灌索引，重灌后 chunk_id 全部重排，
`eval/dataset.jsonl` 里的 gold_chunk_ids 会指向完全不相关的切片（或者是空）。
只有把「gold 切片当时是什么内容」存下来，重灌后才能按内容重新定位。

产物 `eval/gold_snapshot.json` 结构：
    {"chunk_size": 400, "chunk_overlap": 60, "chunks": {"174": {...}}}
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from sqlalchemy import select

from lab.db.models import Chunk, Document
from lab.db.session import dispose_engine, get_sessionmaker

DATASET = Path("eval/dataset.jsonl")
OUT = Path("eval/gold_snapshot.json")


async def main() -> int:
    cases = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines() if line]
    gold_ids = sorted({cid for case in cases for cid in case["gold_chunk_ids"]})
    print(f"数据集 {len(cases)} 条，gold 切片 {len(gold_ids)} 个")

    snapshot: dict[str, dict[str, object]] = {}
    async with get_sessionmaker()() as session:
        rows = await session.execute(
            select(
                Chunk.id,
                Chunk.doc_id,
                Chunk.chunk_index,
                Chunk.page,
                Chunk.kind,
                Chunk.section,
                Chunk.content,
                Chunk.meta,
            ).where(Chunk.id.in_(gold_ids))
        )
        for row in rows.all():
            chunk_id, doc_id, index, page, kind, section, content, meta = row
            doc = await session.scalar(select(Document).where(Document.id == doc_id))
            snapshot[str(chunk_id)] = {
                "doc_id": str(doc_id),
                "filename": doc.filename if doc else "",
                "chunk_index": index,
                "page": page,
                "kind": kind,
                "section": section,
                "content": content,
                "meta": meta,
            }

    missing = [cid for cid in gold_ids if str(cid) not in snapshot]
    if missing:
        print(f"!! 有 {len(missing)} 个 gold 切片不在库里：{missing[:10]}")
        return 1

    payload = {"chunk_size": 400, "chunk_overlap": 60, "chunks": snapshot}
    OUT.write_bytes((json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    size = OUT.stat().st_size
    print(f"OK {OUT} {size} B，{len(snapshot)} 个切片")
    for cid in gold_ids[:2]:
        entry = snapshot[str(cid)]
        print(f"  样本 {cid}: {entry['filename']} p{entry['page']} {str(entry['content'])[:60]}")
    await dispose_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

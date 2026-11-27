"""W4-D6 上半：`POST /v1/documents`（上传并索引）+ `GET /v1/search`（向量检索）。

为什么独立成 `register_rag_routes(app)` 而不是继续在 `create_app()` 里写闭包：
`main.py` 已经 640 行（聊天 / SSE / 抽取 / 指标 / 账本），再塞 RAG 就没人愿意读了。
`create_app()` 里只加一行 `register_rag_routes(app)`，路由本身在这里。

状态码约定（客户端和调试页都依赖这个表）：

| 情况 | 状态码 | code |
| --- | --- | --- |
| 新建并索引成功 | 201 | — |
| 内容哈希已存在（幂等跳过） | 200 | — |
| 扩展名不支持 | 415 | `unsupported_format` |
| 文件超过 20MB | 413 | `document_too_large` |
| 解析/清洗失败（加密、空文本层、坏包） | 422 | `parse_error` 及其子类 |
| 没有 embedding 凭据 | 503 | `embedding_not_configured` |
| embedding 服务报错 | 502 | `embedding_error` |

`skipped` 用 200 而不是 409：重复上传同一份文档不是错误，是幂等语义 ——
客户端拿到 200 + `created=false` 就能继续用返回的 `document_id`，不需要写分支。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Query, Response, UploadFile
from fastapi import Path as PathParam
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from lab import audit
from lab.api.auth import require_token
from lab.api.rag_deps import (
    EmbedderDep,
    HybridSearcherDep,
    IndexerDep,
    RerankerDep,
    SearcherDep,
    SessionDep,
)
from lab.api.rag_schemas import (
    DocumentDeleted,
    DocumentList,
    DocumentListItem,
    DocumentOut,
    IndexInfoResponse,
    RerankMeta,
    SearchResponse,
    hit_to_out,
)
from lab.core.config import get_settings
from lab.core.errors import AppError
from lab.db.models import Chunk, Document
from lab.rag.errors import EmbeddingError, UnsupportedFormatError
from lab.rag.hybrid import DEFAULT_RRF_K
from lab.rag.lexical import BM25Params
from lab.rag.parsing import SUPPORTED_SUFFIXES
from lab.rag.rerank.pipeline import rerank_model_name
from lab.rag.upload import save_upload, upload_dir

logger = logging.getLogger(__name__)

#: 检索返回条数的上限。20 是"够调试页看一屏"的量级；再大就该上 rerank 而不是堆 top_k。
MAX_TOP_K = 20

#: 粗排候选池的上限。RRF 融合前每路拉多少条，W6 扫参时给个上界免得一次拉太多。
MAX_CANDIDATES = 200

#: 文档列表一次最多返回多少份。知识库是"人管的语料"，这个量级够用；
#: 真到几千份该做分页而不是把列表拉长（见 `DocumentList` 为什么不直接返回数组）。
MAX_DOCUMENTS = 500

#: 路径参数声明。和 `chat_routes.py:57` 同一个理由：`Path()` 写在参数默认值里
#: 会被 ruff B008 判成「定义时求值」，而 FastAPI 确实需要它在定义时存在。
DocumentIdPath = Annotated[uuid.UUID, PathParam(description="documents.id")]

#: 内容寻址前缀：`save_upload()` 落盘时拼的 sha256 前 16 位 + 连字符。
#: `(?=.)` 保证剥完不会剩空串 —— 哪怕真有个叫 `0123456789abcdef-.pdf` 的文件。
_CONTENT_ADDRESS_RE = re.compile(r"^[0-9a-f]{16}-(?=.)")


class DocumentNotFoundError(AppError):
    """按 id 找不到文档。404 而不是 500：这是「那个东西不存在」，不是服务坏了。"""

    code = "document_not_found"


def register_rag_routes(app: FastAPI) -> None:
    """把 RAG 的两个端点注册到应用上。"""

    @app.post(
        "/v1/documents",
        status_code=201,
        tags=["rag"],
        summary="上传文档，解析 + 清洗 + 切片 + 向量化后入库",
        dependencies=[Depends(require_token)],
    )
    async def upload_document(
        response: Response,
        file: Annotated[UploadFile, File(description="pdf / docx / pptx / 图片")],
        session: SessionDep,
        embedder: EmbedderDep,
        indexer: IndexerDep,
    ) -> DocumentOut:
        """上传一份文档并建立索引。

        先用扩展名挡掉不支持的格式（便宜），再读字节（贵）。体积校验在
        `save_upload()` 里做，和"写盘"放在一起，新加路由不会漏。
        """
        started = time.perf_counter()
        raw_name = file.filename or ""
        suffix = Path(raw_name).suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            raise UnsupportedFormatError(
                f"不支持的文件类型：{suffix or '（没有扩展名）'}",
                detail="支持：" + "、".join(sorted(SUPPORTED_SUFFIXES)),
            )

        payload = await file.read()
        path = save_upload(raw_name, payload)

        # 事务边界在这里：`index_document` 只 flush，提交由端点决定 ——
        # 这样"解析成功但向量化失败"不会在库里留下半份文档（D15）。
        stats = await indexer(session, path, embedder=embedder)
        await session.commit()

        # 记在 commit 之后：提交失败会抛到上面去，走不到这里，于是审计里
        # 不会出现"入库成功"而库里其实没有的那条假记录。
        await asyncio.to_thread(
            audit.record,
            "document.change",
            outcome="ok",
            target=path.name,
            detail=(
                "内容与已有文档一致，未重复入库"
                if stats.skipped
                else f"入库完成：{stats.page_count} 页 / {stats.chunk_count} 切片"
            ),
            data={
                "document_id": str(stats.document_id) if stats.document_id else None,
                "skipped": stats.skipped,
                "pages": stats.page_count,
                "chunks": stats.chunk_count,
            },
        )

        document_id = stats.document_id
        if document_id is None:
            raise AppError(
                "索引完成但没有返回 document_id",
                detail="内部一致性错误：index_document 必须返回新建或已存在文档的 id",
            )

        status = "skipped" if stats.skipped else "indexed"
        page_count = stats.page_count
        filename = path.name
        if stats.skipped:
            response.status_code = 200
            existing: Document | None = await _get_document(session, document_id)
            if existing is not None:
                # `Document.page_count` 允许 NULL（还没解析完的文档），跳过分支拿到 None
                # 时保留本次索引的页数，而不是把响应里的页数写成 null。
                page_count = existing.page_count or page_count
                filename = existing.filename

        return DocumentOut(
            document_id=document_id,
            filename=filename,
            doc_type=_doc_type_of(filename),
            page_count=page_count,
            chunk_count=stats.chunk_count,
            status=status,
            created=not stats.skipped,
            embedded_count=stats.embedded_count,
            reused_count=stats.reused_count,
            took_ms=int((time.perf_counter() - started) * 1000),
        )

    @app.get(
        "/v1/documents",
        tags=["rag"],
        summary="列出知识库里的文档（按入库时间倒序）",
        dependencies=[Depends(require_token)],
    )
    async def list_documents(session: SessionDep) -> DocumentList:
        """列出全部文档 + 每份的切片数与磁盘文件大小。

        为什么切片数用聚合子查询而不是 `len(document.chunks)`：后者会为 500 份
        文档各发一次 `SELECT * FROM chunks WHERE doc_id = ?`，把每个切片的正文
        （几百字）全拉进内存只为数个数。`count()` 子查询在库里算完只回来一个数字，
        一次请求就够。

        文件大小只能从磁盘拿（`documents` 表没有大小字段，也不该为此加一列 +
        迁移），所以这里是 N 次 `stat()`。实测 22 份文档全部命中不到 1 ms ——
        相比之下为它开线程池反而更慢。真到几千份再谈缓存。

        不按 `doc_type` / `status` 过滤：库里 22 份全是 `indexed`，加过滤条件
        只是给前端多几个没人用的下拉框。真需要时再加查询参数。
        """
        chunk_count = (
            select(func.count())
            .select_from(Chunk)
            .where(Chunk.doc_id == Document.id)
            .scalar_subquery()
        )
        rows = (
            await session.execute(
                select(
                    Document.id,
                    Document.filename,
                    Document.page_count,
                    Document.status,
                    Document.created_at,
                    chunk_count.label("chunk_count"),
                )
                .order_by(Document.created_at.desc(), Document.id.desc())
                .limit(MAX_DOCUMENTS)
            )
        ).all()

        total = (await session.execute(select(func.count()).select_from(Document))).scalar_one()

        return DocumentList(
            documents=[
                DocumentListItem(
                    document_id=row[0],
                    filename=row[1],
                    display_name=display_name(row[1]),
                    suffix=_suffix_of(row[1]),
                    size_bytes=_file_size(row[1]),
                    # `page_count` 允许 NULL（还没解析完的文档），列表里填 0 而不是
                    # 让字段变成 `int | None`：界面上「0 页」和「-」对用户没区别，
                    # 但多一个可空字段就要在每个渲染点都写 `?? 0`。
                    page_count=row[2] or 0,
                    chunk_count=row[5],
                    status=row[3],
                    created_at=row[4],
                )
                for row in rows
            ],
            total=total,
        )

    @app.delete(
        "/v1/documents/{document_id}",
        tags=["rag"],
        summary="删除文档（切片与词频由数据库级联清理，磁盘原件保留）",
        dependencies=[Depends(require_token)],
    )
    async def delete_document(
        session: SessionDep,
        document_id: DocumentIdPath,
    ) -> DocumentDeleted:
        """从知识库里删掉一份文档。

        **切片与词频不用手工删**：`chunks.doc_id` 和 `chunk_terms.chunk_id` 都是
        `ON DELETE CASCADE`（迁移 `w4_0001_rag_schema.py:106`、`w5_0001_chunk_terms.py:38`），
        `Document.chunks` 又带 `passive_deletes=True`，所以一条 `DELETE` 就让三张表
        一起清干净。实测最重的一份（143 切片 / 15,665 词频行）`delete + flush`
        耗时 27.9 ms —— 不需要异步任务，也不需要 advisory lock。

        **磁盘上的原文件刻意不删**（见 `DocumentDeleted` 的 docstring）：删除的
        语义是「让它不再被检索到」，不是「销毁原件」。而且实测 22 份里 17 份的
        原文件本来就不在磁盘上，为剩下 5 份写一条删文件分支，只会让同一个动作
        有时删文件有时不删。
        """
        document = await session.get(Document, document_id)
        if document is None:
            raise DocumentNotFoundError(f"文档不存在: {document_id}")

        chunk_count = (
            await session.execute(
                select(func.count()).select_from(Chunk).where(Chunk.doc_id == document_id)
            )
        ).scalar_one()

        filename = document.filename
        await session.delete(document)
        await session.flush()
        await session.commit()

        # 放在 commit 之后，理由同入库那条：只记真正生效的变更。
        await asyncio.to_thread(
            audit.record,
            "document.change",
            outcome="ok",
            target=filename,
            detail=f"从知识库移除：删掉 {chunk_count} 个切片（磁盘原文件不动）",
            data={
                "document_id": str(document_id),
                "chunks": chunk_count,
                "removed": True,
            },
        )
        logger.info(
            "document_deleted document_id=%s filename=%s chunks=%d",
            document_id,
            filename,
            chunk_count,
        )
        return DocumentDeleted(deleted=document_id, deleted_chunks=chunk_count)

    @app.get(
        "/v1/search",
        tags=["rag"],
        summary="检索切片（vector / bm25 / hybrid）",
        dependencies=[Depends(require_token)],
    )
    async def search(
        q: Annotated[str, Query(min_length=1, max_length=500, description="查询文本")],
        session: SessionDep,
        embedder: EmbedderDep,
        searcher: SearcherDep,
        hybrid_searcher: HybridSearcherDep,
        reranker: RerankerDep,
        top_k: Annotated[
            int | None,
            Query(ge=1, le=MAX_TOP_K, description="返回条数；不传则用配置里的 TOP_K"),
        ] = None,
        mode: Annotated[
            str,
            Query(
                pattern="^(vector|bm25|hybrid)$",
                description="检索模式：vector 纯向量 / bm25 纯关键词 / hybrid 混合（默认）",
            ),
        ] = "hybrid",
        rerank: Annotated[
            bool, Query(description="是否精排（rerank）；false 时直接用粗排顺序")
        ] = True,
        rrf_k: Annotated[
            int, Query(ge=1, le=1000, description="RRF 平滑常数 k（仅 hybrid 生效，默认 60）")
        ] = DEFAULT_RRF_K,
        candidates: Annotated[
            int | None,
            Query(ge=1, le=MAX_CANDIDATES, description="粗排候选池大小；不传按是否精排推算"),
        ] = None,
        bm25_k1: Annotated[
            float | None, Query(gt=0, le=10, description="BM25 词频饱和参数 k1（默认 1.2）")
        ] = None,
        bm25_b: Annotated[
            float | None, Query(ge=0, le=1, description="BM25 长度归一强度 b（默认 0.75）")
        ] = None,
    ) -> SearchResponse:
        """按 `mode` 检索切片。

        - `vector`：查询向量化后按余弦距离取最近邻（W4 的行为）；
        - `bm25`：只走关键词通道，查询文本不向量化（省一次 embedding 调用）；
        - `hybrid`：两路各召回一个候选池再 RRF 融合（W5 默认）。

        `rerank=true`（默认）时先粗排取 `rerank_candidates`（默认 20）条，再交给
        `qwen3-rerank` 收敛成 `top_k` 条 —— 只拿 `top_k` 条去重排等于没重排，第 6~20
        名永远上不来（W5 那个"精排零提升"就是这么测出来的假象）。重排失败/没配 key
        时自动降级成粗排顺序，响应里 `rerank.applied=false`。

        查询向量只有 `vector` / `hybrid` 需要。`took_ms` 覆盖 embedding **和**
        SQL 两段，混着看才像用户实际等的时间。
        """
        started = time.perf_counter()
        settings = get_settings()
        # 不传 top_k 就用配置里的 TOP_K（W6 之前这里是死配置：两个端点各写死 5）。
        resolved_top_k = top_k if top_k is not None else min(settings.top_k, MAX_TOP_K)
        # 粗排池必须 >= 精排输出，否则重排只能在已排好的前几条里洗牌。
        pool = (
            candidates
            if candidates is not None
            else (settings.rerank_candidates if rerank else resolved_top_k)
        )
        # 只给一半超参时，另一半用 BM25Params 的默认值补齐，免得调用方还得知道默认值。
        bm25_params: BM25Params | None = None
        if bm25_k1 is not None or bm25_b is not None:
            defaults = BM25Params()
            bm25_params = BM25Params(
                k1=defaults.k1 if bm25_k1 is None else bm25_k1,
                b=defaults.b if bm25_b is None else bm25_b,
            )

        if mode == "bm25":
            # 纯关键词模式不需要查询向量，省一次 embedding 调用（也就能在没配
            # EMBEDDING_API_KEY 的环境里单独验 BM25）。
            raw_hits: list[Any] = list(
                await hybrid_searcher(
                    session,
                    [],
                    q,
                    top_k=pool,
                    mode=mode,
                    rrf_k=rrf_k,
                    candidates=candidates,
                    params=bm25_params,
                )
            )
            outcome = await reranker(q, raw_hits, top_n=resolved_top_k) if rerank else None
            final_hits = raw_hits if outcome is None else outcome.hits
            return SearchResponse(
                query=q,
                top_k=resolved_top_k,
                mode=mode,
                model=None,
                provider=embedder.provider,
                dim=0,
                took_ms=int((time.perf_counter() - started) * 1000),
                hits=[hit_to_out(hit) for hit in final_hits],
                rerank=None
                if outcome is None
                else RerankMeta(
                    applied=outcome.applied,
                    model=outcome.model,
                    candidates=outcome.candidates,
                    took_ms=outcome.took_ms,
                    tokens=outcome.tokens,
                    overlap=outcome.overlap,
                    reason=outcome.reason,
                ),
            )

        vectors = await embedder.embed([q])
        if not vectors:
            raise EmbeddingError("embedding 服务没有返回任何向量", detail=f"query={q!r}")
        vector = vectors[0]

        if mode == "vector":
            raw: list[Any] = list(await searcher(session, vector, top_k=pool))
        else:
            raw = list(
                await hybrid_searcher(
                    session,
                    vector,
                    q,
                    top_k=pool,
                    mode=mode,
                    rrf_k=rrf_k,
                    candidates=candidates,
                    params=bm25_params,
                )
            )
        outcome = await reranker(q, raw, top_n=resolved_top_k) if rerank else None
        final = raw if outcome is None else outcome.hits
        return SearchResponse(
            query=q,
            top_k=resolved_top_k,
            mode=mode,
            model=embedder.model,
            provider=embedder.provider,
            dim=len(vector),
            took_ms=int((time.perf_counter() - started) * 1000),
            hits=[hit_to_out(hit) for hit in final],
            rerank=None
            if outcome is None
            else RerankMeta(
                applied=outcome.applied,
                model=outcome.model,
                candidates=outcome.candidates,
                took_ms=outcome.took_ms,
                tokens=outcome.tokens,
                overlap=outcome.overlap,
                reason=outcome.reason,
            ),
        )

    @app.get(
        "/v1/index-info",
        tags=["rag"],
        summary="索引与精排当前用的是哪个模型（只读）",
        dependencies=[Depends(require_token)],
    )
    def index_info(embedder: EmbedderDep) -> IndexInfoResponse:
        """回答「为什么检索页没有模型可选」。

        检索用的 embedding 模型是**索引的时候**定下来的：`chunks.embedding` 存的是
        某一次 embedding 调用产出的向量。换了模型之后 query 与库里的向量不在同一个
        空间里 —— 余弦距离照样算得出来、照样返回 200，但排序是噪声。
        「看起来正常的错答案」比直接报错恶劣，所以这个值只读：改它要重建全部向量。

        生成段的模型（`/v1/ask` 的 `model`、对话页的模型选择器）是另一件事，
        那个可以按请求切换，不在这里。

        `embedding_model` 取自 embedder 对象本身而不是 `settings.embedding_model`：
        `EMBEDDING_PROVIDER=local` 时真正干活的是 `local_embedding_model`，
        照配置回显会长期显示一个从没被调用过的名字。
        """
        settings = get_settings()
        enabled = settings.rerank_enabled
        return IndexInfoResponse(
            embedding_provider=embedder.provider,
            embedding_model=embedder.model,
            dim=embedder.dim,
            rerank_enabled=enabled,
            rerank_provider=settings.rerank_provider if enabled else None,
            rerank_model=rerank_model_name(settings),
        )


async def _get_document(session: AsyncSession, document_id: uuid.UUID) -> Document | None:
    """按主键取文档；跳过分支要用它补 `page_count` / 落盘文件名。"""
    return await session.get(Document, document_id)


def display_name(filename: str) -> str:
    """把落盘名还原成给人看的名字：去掉内容寻址前缀。

    前缀是 `save_upload()` 拼的 `sha256[:16] + "-"`。只在**确实匹配**时才剥：
    早期用 CLI 直接索引的文档没经过 `save_upload()`，`filename` 本身就是
    `pbc-monetary-policy-report-2026q1.pdf` 这种正常名字；无条件按第一个
    `-` 切会把 `arxiv-2109.01652-....pdf` 截成 `2109.01652-....pdf`。
    """
    return _CONTENT_ADDRESS_RE.sub("", filename)


def _suffix_of(filename: str) -> str:
    """后缀名，小写不含点。图片统一回 `png` / `jpg` 这些原样后缀，不再归并成 `image`。

    列表里那一列是「这个文件是什么格式」，用户下的是 `.pptx` 就该看到 `pptx`；
    归并成 `image` 是**解析器分发**需要的语义，属于另一件事（`_doc_type_of`）。
    """
    return Path(filename).suffix.lower().lstrip(".")


def _file_size(filename: str) -> int | None:
    """磁盘上原文件的字节数；文件不在了返回 None。

    只按 basename 拼路径（库里存的就是 `path.name`），避免 `filename` 里
    意外带目录时 stat 到 `data/uploads/` 外面的东西。
    """
    target = upload_dir() / Path(filename).name
    try:
        return target.stat().st_size
    except OSError:
        return None


def _doc_type_of(filename: str) -> str:
    """从落盘文件名反推解析器类型（`pdf` / `docx` / `pptx` / 图片统一成 `image`）。"""
    suffix = Path(filename).suffix.lower().lstrip(".")
    if suffix in {"png", "jpg", "jpeg", "webp", "bmp"}:
        return "image"
    return suffix

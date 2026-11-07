"""W6：切片参数与 `documents.meta` 的一致性（坑 2）。

幂等键是文件内容哈希，换 `chunk_size` 并不改文件字节；如果只按哈希判重就会
静默 `skipped=True`，参数实验会全部读到旧切片。这里用假 session 把三条路径钉住：
参数一致 → 跳过；参数不一致 → 抛 `IndexParamsMismatchError`；老记录没参数 → 跳过。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from lab.core.config import Settings
from lab.rag.errors import IndexParamsMismatchError
from lab.rag.indexing import index_document


class _FakeSession:
    """只实现 `index_document` 幂等分支用到的那一个方法。"""

    def __init__(self, existing: object | None) -> None:
        self._existing = existing

    async def scalar(self, statement: object) -> object | None:
        return self._existing


def _settings() -> Settings:
    return Settings.model_validate({"LLM_API_KEY": "sk-test", "EMBEDDING_API_KEY": ""})


def _existing(chunk_size: int | None = None) -> object:
    chunk = {} if chunk_size is None else {"chunk_size": chunk_size, "chunk_overlap": 60}
    return SimpleNamespace(id=None, meta={"chunk": chunk})


def _pdf(tmp_path: Path) -> Path:
    path = tmp_path / "report.pdf"
    path.write_bytes(b"%PDF-1.4\n%fake\n")
    return path


async def test_same_chunk_params_is_skipped(tmp_path: Path) -> None:
    session = _FakeSession(_existing(400))

    stats = await index_document(
        cast("AsyncSession", session), _pdf(tmp_path), settings=_settings()
    )

    assert stats.skipped is True
    assert stats.chunk_count == 0


async def test_different_chunk_size_raises(tmp_path: Path) -> None:
    session = _FakeSession(_existing(400))

    with pytest.raises(IndexParamsMismatchError) as excinfo:
        await index_document(
            cast("AsyncSession", session),
            _pdf(tmp_path),
            settings=_settings(),
            chunk_size=300,
            chunk_overlap=45,
        )

    assert excinfo.value.code == "index_params_mismatch"
    assert "--reset-index" in str(excinfo.value)


async def test_legacy_meta_without_params_is_skipped(tmp_path: Path) -> None:
    session = _FakeSession(_existing())

    stats = await index_document(
        cast("AsyncSession", session), _pdf(tmp_path), settings=_settings()
    )

    assert stats.skipped is True

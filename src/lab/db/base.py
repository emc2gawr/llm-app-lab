"""RAG 数据侧的声明式基类：统一约束命名（naming_convention），供 alembic autogenerate 稳定比对。

名字若由 Postgres 自动生成，换环境 / 版本就可能不同，autogenerate 会重复建或删错约束。
"""

from __future__ import annotations

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

#: 约束命名模板。`%(column_0_N_name)s` 表示「前 N 个列名用下划线连起来」。
#: 例：chunks 的 (doc_id, chunk_index) 唯一约束 → uq_chunks_doc_id_chunk_index
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """所有表模型的基类。`Base.metadata` 是 alembic autogenerate 的唯一真相来源。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)

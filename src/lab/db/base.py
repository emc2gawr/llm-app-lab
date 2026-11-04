"""W4-D1：RAG 数据侧的声明式基类。

这里只做一件事，但它是后面所有迁移的隐性地基：**给约束统一命名**。

为什么要统一命名约定（naming_convention）：
    Alembic 的 autogenerate 靠「名字」判断一个约束是不是存在。如果约束名由 Postgres
    自动生成（`chunks_pkey`、`chunks_doc_id_fkey`），换个环境、换个 PG 版本，名字就可能不同，
    于是 autogenerate 会以为「这个索引/约束不存在」而重复创建，或者想删一个它以为叫 A 的东西
    实际叫 B。命名约定让「同一个 schema 在任何环境里都生成同一个名字」。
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

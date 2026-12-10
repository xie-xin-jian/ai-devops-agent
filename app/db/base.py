"""共享 ORM 基类与列类型（新表从这里继承）。

为什么单独一个 ``Base``：旧模型全部挂在 ``agent.persistence.models.Base`` 上，
迁移期两套 metadata 并存；新表使用本 Base 才能真正享受：

- 稳定的约束命名约定（:data:`NAMING_CONVENTION`），使 Alembic autogenerate 与
  生产库约束名可预测，`downgrade` 才可能真正可执行（见 ``docs/06-DB迁移方案.md`` §4）；
- ``timestamptz`` + 服务端 ``now()`` 默认值，替代应用层 ``datetime.now()``；
- 方言变体列类型（SQLite 自增 / JSONB），测试库与生产库行为一致。

本模块只在导入时依赖 SQLAlchemy，不会被 ``scripts/selfcheck.py`` 加载。
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import BigInteger, DateTime, Integer, MetaData, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import JSON

#: 约束命名约定：``ix_表_列`` / ``uq_表_列`` / ``ck_表_名`` / ``fk_表_列_引用表`` / ``pk_表``。
#: 固定下来后，Alembic 生成的 DDL 与文档里的迁移清单可以使用同一个名字。
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

#: SQLite 只对 ``INTEGER`` 主键自增，BIGINT 代理键需要方言变体才能在测试库使用。
BIGINT_PK = BigInteger().with_variant(Integer, "sqlite")

#: Postgres 用 JSONB，其它方言退回 JSON。
JSON_VALUE = JSON().with_variant(JSONB, "postgresql")


class Base(DeclarativeBase):
    """新表基类（与旧 ``agent.persistence.models.Base`` 互相独立）。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """``created_at`` / ``updated_at``：服务端时间，统一 ``timestamptz``。"""

    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

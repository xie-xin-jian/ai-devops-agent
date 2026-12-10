"""数据库层接缝：``app.db`` 是新代码访问持久化的唯一入口。

Phase 0 只交付边界，不搬迁表模型：

- :mod:`app.db.base` —— 新的 ORM 基类、命名约定与共享列类型；
- :mod:`app.db.session` —— 引擎/会话工厂与事务边界（同步为主，异步留给 DBOS 阶段）；
- :mod:`app.db.models` —— 19 张表的登记表 + 懒加载 ``metadata()``，物理来源暂时
  仍是 ``agent.persistence.models``，从 Phase 4 起逐表切入本包。

本模块刻意不在导入期引入 SQLAlchemy/pydantic，保证零依赖自检可运行。
"""

from __future__ import annotations

__all__: list[str] = []

"""19 张业务表的登记表（Phase 0 契约锚点）。

表模型的**物理定义**暂时仍在 ``agent.persistence.models``：那是一份 503 行、
已被 6 个 Alembic revision 验证过的仓储代码。Phase 0 的目标是先把"边界"钉住，
而不是在无法安装依赖的环境里手抄一份无法导入验证的模型副本：

1. 新代码只从 ``app.db`` 访问表（登记表 + 懒加载 metadata），
   ``scripts/schema_snapshot.py`` 把"有哪些表、每张表有哪些列"
   冻结成 ``contracts/golden/schema.json``，任何漂移都会让自检失败；
2. Phase 4 起按领域逐表把类搬进 ``app/db/models/``，每搬一张就从 :data:`TABLES`
   删一项；搬完时本模块只保留 ``metadata()`` 的转发。

因此 ``TABLES`` **就是**迁移进度表，不要为了"看起来干净"提前删除条目。
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

#: 现有业务表清单（顺序 = 旧模型定义顺序，便于人工比对）。
#: 迁移到 ``app/db/models/`` 时逐项删除，并在同一 PR 里更新
#: ``contracts/golden/schema.json``。
TABLES: tuple[str, ...] = (
    "audit_events",
    "run_usage",
    "targets",
    "tasks",
    "task_dependencies",
    "memories",
    "pending_actions",
    "cron_jobs",
    "cron_logs",
    "background_tasks",
    "sessions",
    "messages",
    "session_contexts",
    "runs",
    "run_snapshots",
    "eval_batches",
    "eval_trials",
    "eval_tool_calls",
    "eval_scores",
)

#: 物理模型的当前来源（Phase 4 之前）。
LEGACY_MODEL_MODULE = "agent.persistence.models"


def legacy_base() -> Any:
    """返回旧模型的 ``Base``（懒加载，避免包导入即依赖 SQLAlchemy）。"""

    return import_module(LEGACY_MODEL_MODULE).Base


def metadata() -> Any:
    """当前生效的 ``MetaData``。

    Alembic 的 ``target_metadata``、只读查询与运维脚本都应通过这里取，
    这样逐表迁移期间调用方无需改代码。
    """

    return legacy_base().metadata


def table_names() -> tuple[str, ...]:
    """``metadata`` 里实际注册的表名（与 :data:`TABLES` 的一致性由测试守护）。"""

    return tuple(sorted(metadata().tables))

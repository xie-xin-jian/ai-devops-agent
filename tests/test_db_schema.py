"""``app.db`` 与旧模型的一致性契约（零依赖：只读源码 AST + 子进程快照）。

这批测试回答一个具体问题：**新接缝有没有偷偷少表/少列**。
Phase 4 之前表模型仍在 ``agent/persistence/models.py``，所以断言的是：

1. ``app.db.models.TABLES`` 与旧模型里的 ``__tablename__`` 完全一致且为 19 张；
2. ``contracts/golden/schema.json`` 与当前源码一致（列/可空/主键/外键/表级约束）。

手工跑：``python tests/test_db_schema.py``；有 pytest 时会被自动收集。
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def legacy_table_names() -> tuple[str, ...]:
    """按定义顺序返回旧模型里的表名。"""

    source = (ROOT / "agent" / "persistence" / "models.py").read_text(encoding="utf-8-sig")
    names: list[str] = []
    for node in ast.parse(source).body:
        if not isinstance(node, ast.ClassDef):
            continue
        for statement in node.body:
            if isinstance(statement, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "__tablename__"
                for target in statement.targets
            ):
                if isinstance(statement.value, ast.Constant) and isinstance(
                    statement.value.value, str
                ):
                    names.append(statement.value.value)
    return tuple(names)


def test_registry_matches_legacy_models() -> None:
    from app.db import models

    legacy = legacy_table_names()
    assert len(legacy) == 19, legacy
    assert models.TABLES == legacy, (
        "app.db.models.TABLES 必须逐项等于旧模型的 __tablename__（顺序也一致）"
    )


def test_golden_snapshot_is_current() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "schema_snapshot.py"), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_legacy_metadata_is_reachable_lazily() -> None:
    """``metadata()`` 需要 SQLAlchemy；缺失时应是可读的 ImportError/ModuleNotFoundError。"""

    from app.db import models

    assert models.LEGACY_MODEL_MODULE == "agent.persistence.models"
    try:
        import sqlalchemy  # noqa: F401
    except ImportError:
        try:
            models.metadata()
        except ModuleNotFoundError:
            pass
        else:  # pragma: no cover - 仅在没有 SQLAlchemy 时走到
            raise AssertionError("缺少 SQLAlchemy 时 metadata() 不应静默成功")


if __name__ == "__main__":
    test_registry_matches_legacy_models()
    test_golden_snapshot_is_current()
    test_legacy_metadata_is_reachable_lazily()
    print("ok   db-schema")

"""``app.db.session`` 的语义等价测试（零依赖：不建连接、不导入 SQLAlchemy）。

旧 ``agent/persistence/database.py`` 的会话参数是被生产验证过的，新封装必须逐项
保持等价；这里用鸭子类型的小对象代替 Settings，因此不需要 pydantic。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import session as db_session  # noqa: E402


def _settings(url: str) -> SimpleNamespace:
    return SimpleNamespace(
        database_url=url,
        db_pool_size=5,
        db_max_overflow=10,
        db_connect_timeout=7,
    )


def test_enabled_reflects_dsn() -> None:
    assert db_session.enabled(_settings("postgresql://user@db/app"))
    assert not db_session.enabled(_settings("   "))
    assert not db_session.enabled(SimpleNamespace(database_url=None))


def test_postgres_kwargs_match_legacy_database_py() -> None:
    kwargs = db_session.engine_kwargs(_settings("postgres://user@db/app"))
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["pool_size"] == 5
    assert kwargs["max_overflow"] == 10
    assert kwargs["pool_timeout"] == 7
    assert kwargs["connect_args"] == {"connect_timeout": 7}


def test_sqlite_kwargs_match_legacy_database_py() -> None:
    kwargs = db_session.engine_kwargs(_settings("sqlite:///./data/app.db"))
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["connect_args"] == {"check_same_thread": False, "timeout": 30}
    assert "pool_size" not in kwargs


def test_url_variants() -> None:
    assert db_session.sync_url("postgres://u@h/d") == "postgresql://u@h/d"
    assert db_session.async_url("postgresql://u@h/d") == "postgresql+psycopg://u@h/d"
    assert db_session.async_url("sqlite:///./data/app.db") == "sqlite+aiosqlite:///./data/app.db"
    # 已是异步驱动的不重复改写
    assert db_session.async_url("postgresql+psycopg://u@h/d") == "postgresql+psycopg://u@h/d"
    assert db_session.async_url("sqlite+aiosqlite:///x.db") == "sqlite+aiosqlite:///x.db"


def test_missing_dsn_raises_database_unavailable() -> None:
    db_session.reset_state()
    try:
        db_session.get_engine(_settings(""))
    except db_session.DatabaseUnavailable:
        pass
    else:  # pragma: no cover
        raise AssertionError("空 DSN 必须抛 DatabaseUnavailable")
    finally:
        db_session.reset_state()


if __name__ == "__main__":
    test_enabled_reflects_dsn()
    test_postgres_kwargs_match_legacy_database_py()
    test_sqlite_kwargs_match_legacy_database_py()
    test_url_variants()
    test_missing_dsn_raises_database_unavailable()
    print("ok   db-session")

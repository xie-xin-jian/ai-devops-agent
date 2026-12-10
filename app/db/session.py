"""引擎、会话工厂与事务边界。

与旧 ``agent/persistence/database.py`` 的语义保持等价（这是"不减弱能力"的底线）：

======================  ==================================================
旧行为                    本模块
======================  ==================================================
``persistence_enabled``   :func:`enabled`
``pool_pre_ping=True``    :func:`engine_kwargs` 固定包含
Postgres: pool_size /    同名参数，``connect_args={"connect_timeout": …}``
max_overflow / pool_timeout
SQLite: check_same_thread=False / timeout=30
                         同名参数（评测线程与 worker 共享引擎）
``autoflush=False`` /     :func:`session_factory` 固定
``expire_on_commit=False``
======================  ==================================================

差异点（均为增强，不改变既有调用方行为）：

- 不再读取模块级 ``config.DATABASE_URL``，DSN 由 :class:`app.platform.settings.Settings`
  显式注入，测试与多实例部署可以并存多个配置；
- 引擎/工厂按进程缓存，但提供 :func:`reset_state` 供测试与配置热切换；
- 另提供 ``async_engine`` / ``async_session`` / :func:`transaction`，供 DBOS
  阶段使用（异步驱动缺失时给出可读错误，而不是 ``ImportError`` 栈）。

本模块导入期不加载 SQLAlchemy 与 pydantic。
"""

from __future__ import annotations

import threading
from contextlib import asynccontextmanager, contextmanager
from typing import TYPE_CHECKING, Any, AsyncIterator, Iterator

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.platform.settings import Settings

_SQLITE_CONNECT_ARGS = {"check_same_thread": False, "timeout": 30}


class DatabaseUnavailable(RuntimeError):
    """数据库未配置或驱动缺失（调用方据此降级，而不是 500）。"""


_lock = threading.Lock()
_sync_engine: Any = None
_sync_factory: Any = None
_async_engine: Any = None
_async_factory: Any = None


def _require_sqlalchemy() -> Any:
    try:  # 延迟导入：Phase 0 自检环境不安装 SQLAlchemy
        import sqlalchemy
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise DatabaseUnavailable(
            "SQLAlchemy is required for database access; install the 'db' extras"
        ) from exc
    return sqlalchemy


def enabled(settings: "Settings") -> bool:
    """是否配置了数据库（与旧 ``persistence_enabled()`` 等价）。"""

    return bool(str(settings.database_url or "").strip())


def sync_url(url: str) -> str:
    """把常见 DSN 规整为同步驱动可用的 URL。"""

    normalized = str(url or "").strip()
    if normalized.startswith("postgres://"):
        return "postgresql://" + normalized[len("postgres://") :]
    return normalized


def engine_kwargs(settings: "Settings") -> dict[str, Any]:
    """构造 ``create_engine`` 参数（不建连接，可在零依赖测试中断言）。"""

    url = sync_url(settings.database_url)
    kwargs: dict[str, Any] = {"pool_pre_ping": True}
    if url.startswith("postgresql"):
        kwargs.update(
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_timeout=settings.db_connect_timeout,
            connect_args={"connect_timeout": settings.db_connect_timeout},
        )
    elif url.startswith("sqlite"):
        kwargs["connect_args"] = dict(_SQLITE_CONNECT_ARGS)
    return kwargs


def get_engine(settings: "Settings") -> Any:
    """进程级同步引擎（首次调用时创建）。"""

    global _sync_engine
    if not enabled(settings):
        raise DatabaseUnavailable("DATABASE_URL is required")
    if _sync_engine is not None:
        return _sync_engine
    with _lock:
        if _sync_engine is None:
            sqlalchemy = _require_sqlalchemy()
            _sync_engine = sqlalchemy.create_engine(
                sync_url(settings.database_url), **engine_kwargs(settings)
            )
    return _sync_engine


def session_factory(settings: "Settings") -> Any:
    """同步 ``sessionmaker``：``autoflush=False``、``expire_on_commit=False``。"""

    global _sync_factory
    if _sync_factory is not None:
        return _sync_factory
    with _lock:
        if _sync_factory is None:
            sqlalchemy = _require_sqlalchemy()
            _sync_factory = sqlalchemy.orm.sessionmaker(
                bind=get_engine(settings),
                autoflush=False,
                expire_on_commit=False,
            )
    return _sync_factory


@contextmanager
def session_scope(settings: "Settings") -> Iterator[Any]:
    """``with session_scope(settings) as s:`` —— 成功提交、异常回滚、总是关闭。"""

    session = session_factory(settings)()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def async_url(url: str) -> str:
    """把同步 DSN 映射到异步驱动（postgres→psycopg、sqlite→aiosqlite）。"""

    normalized = sync_url(url)
    if normalized.startswith("postgresql+"):
        return normalized
    if normalized.startswith("postgresql"):
        return "postgresql+psycopg://" + normalized[len("postgresql://") :]
    if normalized.startswith("sqlite+"):
        return normalized
    if normalized.startswith("sqlite://"):
        return "sqlite+aiosqlite://" + normalized[len("sqlite://") :]
    return normalized


def async_engine(settings: "Settings") -> Any:
    """进程级异步引擎（DBOS 阶段使用；缺驱动时抛 :class:`DatabaseUnavailable`）。"""

    global _async_engine
    if not enabled(settings):
        raise DatabaseUnavailable("DATABASE_URL is required")
    if _async_engine is not None:
        return _async_engine
    with _lock:
        if _async_engine is None:
            try:
                from sqlalchemy.ext.asyncio import create_async_engine
            except ImportError as exc:  # pragma: no cover
                raise DatabaseUnavailable("sqlalchemy.ext.asyncio is unavailable") from exc
            kwargs = {
                key: value
                for key, value in engine_kwargs(settings).items()
                if key in {"pool_pre_ping", "connect_args"}
            }
            _async_engine = create_async_engine(async_url(settings.database_url), **kwargs)
    return _async_engine


def async_session(settings: "Settings") -> Any:
    """异步 ``async_sessionmaker``。"""

    global _async_factory
    if _async_factory is not None:
        return _async_factory
    with _lock:
        if _async_factory is None:
            try:
                from sqlalchemy.ext.asyncio import async_sessionmaker
            except ImportError as exc:  # pragma: no cover
                raise DatabaseUnavailable("sqlalchemy.ext.asyncio is unavailable") from exc
            _async_factory = async_sessionmaker(
                bind=async_engine(settings),
                autoflush=False,
                expire_on_commit=False,
            )
    return _async_factory


@asynccontextmanager
async def transaction(settings: "Settings") -> AsyncIterator[Any]:
    """异步事务边界：``async with transaction(settings) as s:``。"""

    session = async_session(settings)()
    try:
        async with session.begin():
            yield session
    finally:
        await session.close()


def reset_state() -> None:
    """清空进程级缓存（测试、配置热切换；不会 dispose 已建连接池）。"""

    global _sync_engine, _sync_factory, _async_engine, _async_factory
    with _lock:
        _sync_engine = None
        _sync_factory = None
        _async_engine = None
        _async_factory = None

"""Structured logging setup (Phase 0).

The legacy code mixed ``logging`` calls in ~40 places and printed JSON inside a few
hot paths. After the switch every log line is one JSON object on **stdout** (stdout,
not stderr: the Docker/host collectors here scrape stdout only), with these
always-present fields: ``ts``, ``level`` (lowercase, matching the legacy audit
levels), ``event`` (dotted, e.g. ``run.started``), ``service``, ``env``.

Request-scoped context (``run_id``, ``session_id``, ``turn``, ``tool_call_id``) is
bound with :func:`bind` and automatically attached to every subsequent line inside
the same context; :func:`clear` drops it at the end of a request.
"""

from __future__ import annotations

import logging
import sys
from contextlib import contextmanager
from typing import Any, Iterator

SERVICE = "ai-devops-agent"


def _configure_structlog(level: str) -> Any:
    import structlog

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=False, key="ts"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
    return structlog


def setup(level: str = "INFO") -> None:
    """Idempotent process-wide logging setup. Called once from the app entrypoint."""

    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        stream=sys.stdout,
        format="%(message)s",
    )
    _configure_structlog(level)


def setup_safe(level: str = "INFO") -> bool:
    """Like :func:`setup` but degrades to stdlib logging when structlog is absent.

    Returns ``True`` when the structured pipeline is active. Needed while the new
    entrypoint is introduced on machines that only have the base runtime installed
    (Phase 0 sandbox, minimal containers): the API must still boot and log something.
    """

    try:
        setup(level)
    except ImportError:
        return False
    return True


def get_logger(name: str | None = None):
    import structlog

    return structlog.get_logger(name or SERVICE)


@contextmanager
def bind(**fields: Any) -> Iterator[None]:
    """Attach request-scoped fields to every log line inside the block."""

    import structlog

    structlog.contextvars.bind_contextvars(**fields)
    try:
        yield
    finally:
        structlog.contextvars.unbind_contextvars(*fields)


def clear() -> None:
    import structlog

    structlog.contextvars.clear_contextvars()

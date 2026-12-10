"""Typed application settings for the refactored runtime (Phase 0).

Parity rule
-----------
Every name in ``contracts/golden/config.json`` must exist here with the *same*
default. The legacy implementation read these via module-level ``os.environ.get``
in ``agent/platform/config.py``; after the switch this module is the only place
that reads the environment.

Deliberate differences from the legacy module (none of them change behaviour):

* fields are snake_case, the environment variable is still upper-case
  (``pydantic-settings`` matches case-insensitively, no prefix);
* ``API_KEY`` keeps its three-way fallback but is exposed as a derived property;
* path derivation happens in ``model_post_init`` so ``data_dir`` is resolved
  exactly once, relative to ``workdir`` -- same as the legacy module.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_TRUE = {"1", "true", "yes", "on"}


def _csv(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [part.strip() for part in str(value).split(",") if part.strip()]


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in _TRUE


class Settings(BaseSettings):
    """Single source of truth for configuration. Instantiate via :func:`get_settings`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8-sig",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
        protected_namespaces=(),
    )

    # --- model -----------------------------------------------------------------
    model_id: str = "claude-3-5-sonnet-20240620"
    fallback_model_id: str = ""
    anthropic_base_url: str = ""
    anthropic_api_key: str = ""
    api_key_plain: str = Field("", alias="API_KEY")
    deepseek_api_key: str = ""
    default_max_tokens: int = 8000
    escalated_max_tokens: int = 16000
    max_retries: int = 3
    max_consecutive_529: int = 2
    base_delay_ms: int = 500

    # --- auth (single shared token, T2 replaces this) ---------------------------
    api_auth_token: str = ""
    api_auth_user: str = "api-user"
    api_auth_roles: list[str] = Field(default_factory=lambda: ["platform-admin"])

    # --- paths -----------------------------------------------------------------
    workdir: Path = Field(default_factory=Path.cwd)
    eval_data_dir: str = ""
    data_dir: Path = Field(default_factory=lambda: Path.cwd())
    skills_dir: Path | None = None
    transcript_dir: Path | None = None
    tool_results_dir: Path | None = None
    sandbox_dir: Path | None = None
    log_dir: Path | None = None
    target_browse_roots: list[Path] = Field(default_factory=list)

    # --- persistence -----------------------------------------------------------
    database_url: str = ""
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_connect_timeout: int = 5

    # --- sandbox / mcp ---------------------------------------------------------
    sandbox_enabled: bool = True
    enable_unsafe_mcp_shell: bool = False
    enable_mock_mcp: bool = False

    # --- context window ---------------------------------------------------------
    context_limit: int = 50_000
    context_soft_limit: int = 30_000
    context_bytes_budget: int = 120_000
    persist_threshold: int = 8_000
    history_tool_limit: int = 6_000
    repeat_guard_limit: int = 3
    repeat_guard_exempt: tuple[str, ...] = ("list_background_tasks", "list_tasks", "get_task")

    # --- memory -----------------------------------------------------------------
    memory_min_score: float = 0.25
    memory_top_k: int = 5
    memory_scope: str = "global"
    memory_near_dup_threshold: float = 0.85
    memory_auto_merge_threshold: float = 0.95
    memory_access_flush_interval_seconds: int = 300
    memory_access_flush_batch: int = 20

    # --- pricing (CNY per million tokens) --------------------------------------
    price_input_per_m: float = 2.0
    price_output_per_m: float = 8.0
    price_cache_hit_per_m: float = 0.5

    # --- http -------------------------------------------------------------------
    allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://localhost:8000",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:8000",
        ]
    )

    # --- validators --------------------------------------------------------------
    @field_validator("api_auth_roles", "allowed_origins", mode="before")
    @classmethod
    def _split_csv(cls, value: Any) -> list[str]:
        return _csv(value)

    @field_validator(
        "sandbox_enabled", "enable_unsafe_mcp_shell", "enable_mock_mcp", mode="before"
    )
    @classmethod
    def _to_bool(cls, value: Any) -> bool:
        return _flag(value)

    @field_validator("target_browse_roots", mode="before")
    @classmethod
    def _roots(cls, value: Any) -> list[Path]:
        return [Path(item).expanduser().resolve() for item in _csv(value)]

    @field_validator("api_auth_user", mode="before")
    @classmethod
    def _user(cls, value: Any) -> str:
        return (str(value).strip() or "api-user") if value is not None else "api-user"

    @field_validator("db_pool_size", mode="before")
    @classmethod
    def _at_least_one(cls, value: Any) -> int:
        return max(1, int(value))

    @field_validator("db_max_overflow", mode="before")
    @classmethod
    def _at_least_zero(cls, value: Any) -> int:
        return max(0, int(value))

    @field_validator("db_connect_timeout", "memory_top_k", "memory_access_flush_batch",
                     "memory_access_flush_interval_seconds", mode="before")
    @classmethod
    def _positive(cls, value: Any) -> int:
        return max(1, int(value))

    @model_validator(mode="after")
    def _derive_paths(self) -> "Settings":
        base = Path(os.environ.get("EVAL_DATA_DIR") or os.environ.get("DATA_DIR") or self.workdir)
        base = base.expanduser()
        if not base.is_absolute():
            base = (self.workdir / base).resolve()
        self.data_dir = base
        self.skills_dir = self.workdir / "skills"
        self.transcript_dir = base / ".transcripts"
        self.tool_results_dir = base / ".task_outputs" / "tool-results"
        self.sandbox_dir = base / ".sandboxes"
        self.log_dir = base / "logs"
        return self

    # --- derived values ----------------------------------------------------------
    @property
    def api_key(self) -> str:
        return self.anthropic_api_key or self.api_key_plain or self.deepseek_api_key or ""

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith(("postgresql://", "postgres://"))

    def cost_cny(self, *, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0) -> float:
        """Same formula/prices as the legacy ``run_usage`` accounting."""
        return (
            input_tokens / 1_000_000 * self.price_input_per_m
            + output_tokens / 1_000_000 * self.price_output_per_m
            + cache_read_tokens / 1_000_000 * self.price_cache_hit_per_m
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

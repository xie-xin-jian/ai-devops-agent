"""Application error taxonomy (Phase 0).

Every failure that crosses the tool / API boundary becomes an :class:`AppError`
with a stable ``code``. The codes are part of the contract: the frontend maps
them to Chinese messages and the audit trail stores them verbatim, so the
string values must not change casually (see ``contracts/golden``).

Standard-library only: this module must be importable without any dependency.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    # request / auth
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    VALIDATION_FAILED = "validation_failed"
    CONFLICT = "conflict"
    RATE_LIMITED = "rate_limited"

    # policy
    POLICY_DENIED = "policy_denied"
    APPROVAL_REQUIRED = "approval_required"
    APPROVAL_EXPIRED = "approval_expired"
    PATH_ESCAPE = "path_escape"
    SENSITIVE_FILE = "sensitive_file"

    # tools
    TOOL_NOT_FOUND = "tool_not_found"
    TOOL_TIMEOUT = "tool_timeout"
    TOOL_FAILED = "tool_failed"
    TOOL_OUTPUT_TOO_LARGE = "tool_output_too_large"
    DUPLICATE_TOOL_CALL = "duplicate_tool_call"

    # model / context
    MODEL_RATE_LIMIT = "model_rate_limit"
    MODEL_OVERLOADED = "model_overloaded"
    CONTEXT_OVERFLOW = "context_overflow"
    CANCELLED = "cancelled"

    # infrastructure
    DB_UNAVAILABLE = "db_unavailable"
    MCP_UNAVAILABLE = "mcp_unavailable"
    INTERNAL = "internal"


HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.VALIDATION_FAILED: 422,
    ErrorCode.CONFLICT: 409,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.POLICY_DENIED: 403,
    ErrorCode.APPROVAL_REQUIRED: 428,
    ErrorCode.APPROVAL_EXPIRED: 410,
    ErrorCode.PATH_ESCAPE: 400,
    ErrorCode.SENSITIVE_FILE: 403,
    ErrorCode.TOOL_NOT_FOUND: 404,
    ErrorCode.TOOL_TIMEOUT: 504,
    ErrorCode.TOOL_FAILED: 502,
    ErrorCode.TOOL_OUTPUT_TOO_LARGE: 413,
    ErrorCode.DUPLICATE_TOOL_CALL: 409,
    ErrorCode.MODEL_RATE_LIMIT: 429,
    ErrorCode.MODEL_OVERLOADED: 503,
    ErrorCode.CONTEXT_OVERFLOW: 413,
    ErrorCode.CANCELLED: 499,
    ErrorCode.DB_UNAVAILABLE: 503,
    ErrorCode.MCP_UNAVAILABLE: 502,
    ErrorCode.INTERNAL: 500,
}


@dataclass(slots=True)
class AppError(Exception):
    """Base class for expected failures.

    ``message`` is safe to show to the user; ``detail`` is for logs/audit and may
    contain file paths or command output.
    """

    code: ErrorCode = ErrorCode.INTERNAL
    message: str = "internal error"
    detail: str = ""
    context: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # NOTE: zero-argument super() is wrong here -- dataclass(slots=True)
        # replaces the class object, so the captured __class__ cell no longer
        # matches the instance. Call the base explicitly.
        Exception.__init__(self, self.message)

    @property
    def http_status(self) -> int:
        return HTTP_STATUS.get(self.code, 500)

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code.value,
            "message": self.message,
        }
        if self.context:
            payload["context"] = self.context
        return payload

    def with_detail(self, detail: str) -> "AppError":
        self.detail = detail
        return self


class PolicyDenied(AppError):
    code = ErrorCode.POLICY_DENIED  # type: ignore[misc]

    def __init__(self, message: str, *, scope: str = "", detail: str = "") -> None:
        super().__init__(ErrorCode.POLICY_DENIED, message, detail, {"scope": scope} if scope else {})


class ApprovalRequired(AppError):
    def __init__(self, action_id: str, message: str = "action requires approval") -> None:
        super().__init__(ErrorCode.APPROVAL_REQUIRED, message, context={"action_id": action_id})


class ToolFailed(AppError):
    def __init__(self, tool: str, message: str, *, detail: str = "") -> None:
        super().__init__(ErrorCode.TOOL_FAILED, message, detail, {"tool": tool})

from __future__ import annotations

from typing import Any

from ..contracts.common import ErrorCode, FieldError


class AgentError(Exception):
    def __init__(
        self,
        status_code: int,
        code: ErrorCode | str,
        message: str,
        *,
        retryable: bool = False,
        details: list[FieldError] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code.value if isinstance(code, ErrorCode) else code
        self.message = message
        self.retryable = retryable
        self.details = details or []
        self.headers = headers or {}


class RetryableExecutionError(Exception):
    """Raise from an agent handler when the wrapper may retry the attempt."""


class IdempotencyConflictError(Exception):
    def __init__(self, existing_run_id: str) -> None:
        super().__init__("idempotency key was already used with a different request")
        self.existing_run_id = existing_run_id


def internal_error_body(
    code: ErrorCode | str,
    message: str,
    *,
    request_id: str,
    retryable: bool = False,
    details: list[FieldError] | None = None,
) -> dict[str, Any]:
    return {
        "code": code.value if isinstance(code, ErrorCode) else code,
        "message": message,
        "retryable": retryable,
        "request_id": request_id,
        "details": [d.model_dump(mode="json") for d in (details or [])],
    }

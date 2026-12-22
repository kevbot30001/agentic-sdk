from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

CONTRACT_VERSION = "1.0"
REPORT_SCHEMA_VERSION = "1.0"


class AgentModel(BaseModel):
    """Base model for contracts. Unknown fields are rejected on purpose."""

    model_config = ConfigDict(extra="forbid")


# Agent types and configured services alike.
SERVICE_ID_PATTERN = r"^[a-z][a-z0-9-]{1,62}$"


class ErrorCode(StrEnum):
    INVALID_REQUEST = "invalid_request"
    UNSUPPORTED_CONTRACT_VERSION = "unsupported_contract_version"
    INVALID_CONFIGURATION = "invalid_configuration"
    INVALID_OPERATION_INPUT = "invalid_operation_input"
    UNSUPPORTED_OPERATION = "unsupported_operation"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    RUN_NOT_FOUND = "run_not_found"
    RUN_NOT_CANCELLABLE = "run_not_cancellable"
    RESULT_NOT_READY = "result_not_ready"
    RUN_NOT_SUCCESSFUL = "run_not_successful"
    HANDLER_FAILED = "handler_failed"
    HANDLER_TIMEOUT = "handler_timeout"
    ATTEMPT_LIMIT_EXHAUSTED = "attempt_limit_exhausted"
    CONTRACT_VALIDATION_FAILED = "contract_validation_failed"
    INTERNAL_ERROR = "internal_error"
    NOT_FOUND = "not_found"
    NOT_IMPLEMENTED = "not_implemented"
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    CONFIG_REVISION_CONFLICT = "config_revision_conflict"
    SERVICE_UNAVAILABLE = "service_unavailable"


class FieldError(AgentModel):
    field: str = Field(
        description="Dotted path to the invalid field, for example config.profile.skills[0]."
    )
    message: str
    code: str | None = None


class ErrorBody(AgentModel):
    code: str = Field(description="Stable machine-readable error code.")
    message: str
    retryable: bool = False
    request_id: str
    details: list[FieldError] = Field(default_factory=list)


class ErrorResponse(AgentModel):
    error: ErrorBody


class HealthResponse(AgentModel):
    status: Literal["ok", "ready", "not_ready"]


class CollectionWindow(AgentModel):
    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def _end_after_start(self) -> CollectionWindow:
        if self.end <= self.start:
            raise ValueError("collection window end must be after start")
        return self


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def error_envelope(
    *,
    request_id: str,
    code: ErrorCode | str,
    message: str,
    retryable: bool = False,
    details: list[FieldError] | None = None,
) -> dict[str, Any]:
    return ErrorResponse(
        error=ErrorBody(
            code=code.value if isinstance(code, ErrorCode) else code,
            message=message,
            retryable=retryable,
            request_id=request_id,
            details=details or [],
        )
    ).model_dump(mode="json")

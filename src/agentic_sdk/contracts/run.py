from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import AwareDatetime, Field

from .common import (
    CONTRACT_VERSION,
    REPORT_SCHEMA_VERSION,
    SERVICE_ID_PATTERN,
    AgentModel,
    CollectionWindow,
    ErrorBody,
)
from .report import ReportEnvelope


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    RETRYING = "retrying"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class ExecutionLimits(AgentModel):
    timeout_seconds: int = Field(default=1800, ge=1, le=86_400)
    max_attempts: int = Field(default=1, ge=1, le=10)
    max_model_calls: int = Field(default=500, ge=0, le=1000)
    max_tool_calls: int = Field(default=50, ge=0, le=1000)
    max_artifact_bytes: int = Field(default=10_000_000, ge=0, le=1_000_000_000)


class RunSubmission(AgentModel):
    contract_version: str = CONTRACT_VERSION
    platform_run_id: str = Field(min_length=1, max_length=128)
    instance_id: str = Field(
        pattern=SERVICE_ID_PATTERN,
        description=(
            "Configured service instance ID (for example research-radar-theory). "
            "Multiple instances of the same agent type share the agent implementation "
            "but keep separate config, state, deduplication, and checkpoints."
        ),
    )
    operation: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    config_revision: int = Field(ge=1)
    config: dict[str, Any] = Field(
        description="Resolved, non-secret configuration snapshot pinned to this run."
    )
    operation_input: dict[str, Any] = Field(default_factory=dict)
    collection_window: CollectionWindow | None = None
    execution_limits: ExecutionLimits = Field(default_factory=ExecutionLimits)
    idempotency_key: str = Field(min_length=8, max_length=200)


class RunProgress(AgentModel):
    step: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,63}$")
    message: str
    current: int | None = Field(default=None, ge=0)
    total: int | None = Field(default=None, ge=0)
    updated_at: AwareDatetime


class RunEvent(AgentModel):
    sequence: int = Field(ge=1)
    attempt: int = Field(ge=1)
    progress: RunProgress


class RunStatus(AgentModel):
    run_id: str
    instance_id: str
    platform_run_id: str
    operation: str
    config_revision: int
    state: RunState
    cancel_requested: bool = False
    cancel_requested_at: AwareDatetime | None = None
    attempt: int = Field(ge=0)
    max_attempts: int = Field(ge=1)
    progress: RunProgress | None = None
    result_available: bool = False
    error: ErrorBody | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None


class RunAcceptedResponse(AgentModel):
    run: RunStatus
    replay: bool = False


class CancelResponse(AgentModel):
    run_id: str
    state: RunState
    cancel_requested: bool
    accepted_at: AwareDatetime
    message: str


class RunResult(AgentModel):
    run_id: str
    result_schema_version: str = REPORT_SCHEMA_VERSION
    report: ReportEnvelope
    produced_at: AwareDatetime

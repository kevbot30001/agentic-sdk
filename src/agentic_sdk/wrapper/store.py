from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    select,
    text,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import StaticPool

from ..contracts.common import (
    ErrorBody,
    ErrorCode,
    as_utc,
    utcnow,
)
from ..contracts.run import RunEvent, RunProgress, RunResult, RunState, RunSubmission
from ..state_machine import TERMINAL_RUN_STATES, ensure_transition
from .errors import IdempotencyConflictError

TERMINAL_STATE_VALUES = frozenset(state.value for state in TERMINAL_RUN_STATES)


class Base(DeclarativeBase):
    pass


class AgentRunRow(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (
        UniqueConstraint(
            "instance_id",
            "idempotency_key",
            name="uq_agent_runs_instance_idempotency",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    instance_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    platform_run_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    contract_version: Mapped[str] = mapped_column(String(32), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    config_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    config_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    operation_input: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    collection_window: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    execution_limits: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    progress: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    checkpoint: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentRunEventRow(Base):
    __tablename__ = "agent_run_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    progress: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class RunRecord:
    """Detached, immutable-ish view of a run row."""

    __slots__ = (
        "attempt",
        "attempt_token",
        "cancel_requested",
        "cancel_requested_at",
        "checkpoint",
        "collection_window",
        "config_revision",
        "config_snapshot",
        "contract_version",
        "created_at",
        "error",
        "execution_limits",
        "finished_at",
        "id",
        "idempotency_key",
        "instance_id",
        "lease_expires_at",
        "max_attempts",
        "next_attempt_at",
        "operation",
        "operation_input",
        "platform_run_id",
        "progress",
        "request_hash",
        "result",
        "started_at",
        "state",
        "updated_at",
    )

    def __init__(self, row: AgentRunRow) -> None:
        self.id = row.id
        self.instance_id = row.instance_id
        self.platform_run_id = row.platform_run_id
        self.contract_version = row.contract_version
        self.operation = row.operation
        self.config_revision = row.config_revision
        self.config_snapshot = copy.deepcopy(row.config_snapshot)
        self.operation_input = copy.deepcopy(row.operation_input)
        self.collection_window = copy.deepcopy(row.collection_window)
        self.execution_limits = copy.deepcopy(row.execution_limits)
        self.idempotency_key = row.idempotency_key
        self.request_hash = row.request_hash
        self.state = row.state
        self.cancel_requested = row.cancel_requested
        self.cancel_requested_at = as_utc(row.cancel_requested_at)
        self.attempt = row.attempt
        self.max_attempts = row.max_attempts
        self.attempt_token = row.attempt_token
        self.lease_expires_at = as_utc(row.lease_expires_at)
        self.next_attempt_at = as_utc(row.next_attempt_at)
        self.progress = copy.deepcopy(row.progress)
        self.checkpoint = copy.deepcopy(row.checkpoint)
        self.result = copy.deepcopy(row.result)
        self.error = copy.deepcopy(row.error)
        self.created_at = as_utc(row.created_at)
        self.updated_at = as_utc(row.updated_at)
        self.started_at = as_utc(row.started_at)
        self.finished_at = as_utc(row.finished_at)


def _to_record(row: AgentRunRow) -> RunRecord:
    return RunRecord(row)


def _create_engine(database_url: str) -> AsyncEngine:
    kwargs: dict[str, Any] = {"pool_pre_ping": True}
    if database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in database_url:
            kwargs["poolclass"] = StaticPool
    return create_async_engine(database_url, **kwargs)


class AgentRunStore:
    """Durable wrapper state.

    The scaffold uses SQLAlchemy metadata creation for convenience. Before the
    first production deployment this store should move to versioned migrations,
    just like the platform database.
    """

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self.engine = _create_engine(database_url)
        self._sessionmaker = async_sessionmaker(self.engine, expire_on_commit=False)

    async def initialize(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        await self.engine.dispose()

    async def ping(self) -> bool:
        async with self.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True

    @staticmethod
    def request_hash(submission: RunSubmission) -> str:
        payload = submission.model_dump(mode="json", exclude={"idempotency_key"})
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    async def create_run(self, submission: RunSubmission, run_id: str) -> tuple[RunRecord, bool]:
        request_hash = self.request_hash(submission)
        async with self._sessionmaker() as session:
            existing = await session.scalar(
                select(AgentRunRow).where(
                    AgentRunRow.instance_id == submission.instance_id,
                    AgentRunRow.idempotency_key == submission.idempotency_key,
                )
            )
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise IdempotencyConflictError(existing.id)
                return _to_record(existing), True

        now = utcnow()
        data = submission.model_dump(mode="json")
        row = AgentRunRow(
            id=run_id,
            instance_id=submission.instance_id,
            platform_run_id=submission.platform_run_id,
            contract_version=submission.contract_version,
            operation=submission.operation,
            config_revision=submission.config_revision,
            config_snapshot=data["config"],
            operation_input=data["operation_input"],
            collection_window=data["collection_window"],
            execution_limits=data["execution_limits"],
            idempotency_key=submission.idempotency_key,
            request_hash=request_hash,
            state=RunState.QUEUED.value,
            cancel_requested=False,
            attempt=0,
            max_attempts=submission.execution_limits.max_attempts,
            created_at=now,
            updated_at=now,
        )
        async with self._sessionmaker() as session:
            session.add(row)
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                existing = await session.scalar(
                    select(AgentRunRow).where(
                        AgentRunRow.instance_id == submission.instance_id,
                        AgentRunRow.idempotency_key == submission.idempotency_key,
                    )
                )
                if existing is None:
                    raise
                if existing.request_hash != request_hash:
                    raise IdempotencyConflictError(existing.id) from None
                return _to_record(existing), True
            return _to_record(row), False

    async def get_run(self, run_id: str) -> RunRecord | None:
        async with self._sessionmaker() as session:
            row = await session.get(AgentRunRow, run_id)
            return _to_record(row) if row is not None else None

    async def request_cancel(self, run_id: str) -> tuple[RunRecord | None, bool]:
        async with self._sessionmaker() as session:
            row = await session.get(AgentRunRow, run_id)
            if row is None:
                return None, False
            if row.state in TERMINAL_STATE_VALUES:
                return _to_record(row), False
            if not row.cancel_requested:
                now = utcnow()
                row.cancel_requested = True
                row.cancel_requested_at = now
                row.updated_at = now
                await session.commit()
            return _to_record(row), True

    @staticmethod
    def _is_due(row: AgentRunRow, now: datetime) -> bool:
        state = RunState(row.state)
        if state == RunState.QUEUED:
            return True
        if state == RunState.RETRYING:
            due = as_utc(row.next_attempt_at)
            return due is None or due <= now
        if state == RunState.RUNNING:
            lease = as_utc(row.lease_expires_at)
            return lease is not None and lease <= now
        return False

    async def recoverable_run_ids(self, now: datetime | None = None) -> list[str]:
        now = now or utcnow()
        checkable = {
            RunState.QUEUED.value,
            RunState.RETRYING.value,
            RunState.RUNNING.value,
        }
        async with self._sessionmaker() as session:
            rows = (
                await session.scalars(
                    select(AgentRunRow)
                    .where(AgentRunRow.state.in_(checkable))
                    .order_by(AgentRunRow.created_at)
                    .limit(1000)
                )
            ).all()
        return [row.id for row in rows if self._is_due(row, now)]

    async def claim_run(self, run_id: str, lease_seconds: float) -> tuple[RunRecord, str] | None:
        now = utcnow()
        async with self._sessionmaker() as session:
            row = await session.get(AgentRunRow, run_id)
            if row is None or row.state in TERMINAL_STATE_VALUES:
                return None
            if row.cancel_requested or not self._is_due(row, now):
                return None
            if row.attempt >= row.max_attempts:
                ensure_transition(RunState(row.state), RunState.FAILED)
                row.state = RunState.FAILED.value
                row.error = ErrorBody(
                    code=ErrorCode.ATTEMPT_LIMIT_EXHAUSTED.value,
                    message=f"run exhausted {row.max_attempts} attempt(s)",
                    retryable=False,
                    request_id=str(uuid4()),
                ).model_dump(mode="json")
                row.finished_at = now
                row.updated_at = now
                row.attempt_token = None
                row.lease_expires_at = None
                row.next_attempt_at = None
                await session.commit()
                return None

            ensure_transition(RunState(row.state), RunState.RUNNING)
            token = str(uuid4())
            row.attempt += 1
            row.state = RunState.RUNNING.value
            row.attempt_token = token
            row.lease_expires_at = now + timedelta(seconds=lease_seconds)
            row.next_attempt_at = None
            row.updated_at = now
            if row.started_at is None:
                row.started_at = now
            row.error = None
            await session.commit()
            return _to_record(row), token

    async def heartbeat(self, run_id: str, token: str, lease_seconds: float) -> bool:
        now = utcnow()
        async with self._sessionmaker() as session:
            result = await session.execute(
                update(AgentRunRow)
                .where(
                    AgentRunRow.id == run_id,
                    AgentRunRow.attempt_token == token,
                    AgentRunRow.state == RunState.RUNNING.value,
                    AgentRunRow.cancel_requested.is_(False),
                )
                .values(
                    lease_expires_at=now + timedelta(seconds=lease_seconds),
                    updated_at=now,
                )
            )
            await session.commit()
            return bool(result.rowcount)

    async def set_progress(
        self, run_id: str, token: str, progress: RunProgress, *, attempt: int
    ) -> bool:
        now = utcnow()
        async with self._sessionmaker() as session:
            result = await session.execute(
                update(AgentRunRow)
                .where(
                    AgentRunRow.id == run_id,
                    AgentRunRow.attempt_token == token,
                    AgentRunRow.state == RunState.RUNNING.value,
                    AgentRunRow.cancel_requested.is_(False),
                )
                .values(progress=progress.model_dump(mode="json"), updated_at=now)
            )
            if result.rowcount:
                session.add(
                    AgentRunEventRow(
                        run_id=run_id,
                        attempt=attempt,
                        progress=progress.model_dump(mode="json"),
                    )
                )
            await session.commit()
            return bool(result.rowcount)

    async def list_events(self, run_id: str, *, limit: int = 200) -> list[RunEvent]:
        async with self._sessionmaker() as session:
            rows = (
                await session.scalars(
                    select(AgentRunEventRow)
                    .where(AgentRunEventRow.run_id == run_id)
                    .order_by(AgentRunEventRow.id.desc())
                    .limit(limit)
                )
            ).all()
        return [
            RunEvent(
                sequence=row.id,
                attempt=row.attempt,
                progress=RunProgress.model_validate(row.progress),
            )
            for row in reversed(rows)
        ]

    async def is_cancel_requested(self, run_id: str) -> bool:
        async with self._sessionmaker() as session:
            row = await session.get(AgentRunRow, run_id)
            return bool(row is not None and row.cancel_requested)

    async def load_checkpoint(self, run_id: str, token: str) -> dict[str, Any] | None:
        async with self._sessionmaker() as session:
            row = await session.get(AgentRunRow, run_id)
            if (
                row is None
                or row.state != RunState.RUNNING.value
                or row.attempt_token != token
                or row.cancel_requested
            ):
                return None
            return copy.deepcopy(row.checkpoint)

    async def save_checkpoint(self, run_id: str, token: str, checkpoint: dict[str, Any]) -> bool:
        now = utcnow()
        async with self._sessionmaker() as session:
            result = await session.execute(
                update(AgentRunRow)
                .where(
                    AgentRunRow.id == run_id,
                    AgentRunRow.attempt_token == token,
                    AgentRunRow.state == RunState.RUNNING.value,
                    AgentRunRow.cancel_requested.is_(False),
                )
                .values(checkpoint=checkpoint, updated_at=now)
            )
            await session.commit()
            return bool(result.rowcount)

    async def complete_run(self, run_id: str, token: str, result: RunResult) -> str | None:
        now = utcnow()
        async with self._sessionmaker() as session:
            row = await session.get(AgentRunRow, run_id)
            if row is None or row.state != RunState.RUNNING.value or row.attempt_token != token:
                return None
            if row.cancel_requested:
                ensure_transition(RunState.RUNNING, RunState.CANCELLED)
                row.state = RunState.CANCELLED.value
                row.attempt_token = None
                row.lease_expires_at = None
                row.finished_at = now
                row.updated_at = now
                await session.commit()
                return RunState.CANCELLED.value

            ensure_transition(RunState.RUNNING, RunState.SUCCEEDED)
            row.state = RunState.SUCCEEDED.value
            row.result = result.model_dump(mode="json")
            row.error = None
            row.attempt_token = None
            row.lease_expires_at = None
            row.finished_at = now
            row.updated_at = now
            await session.commit()
            return RunState.SUCCEEDED.value

    async def fail_run(
        self,
        run_id: str,
        token: str,
        error: ErrorBody,
        *,
        retryable: bool,
        backoff_seconds: float,
    ) -> str | None:
        now = utcnow()
        async with self._sessionmaker() as session:
            row = await session.get(AgentRunRow, run_id)
            if row is None or row.state != RunState.RUNNING.value or row.attempt_token != token:
                return None
            if row.cancel_requested:
                ensure_transition(RunState.RUNNING, RunState.CANCELLED)
                row.state = RunState.CANCELLED.value
                row.attempt_token = None
                row.lease_expires_at = None
                row.finished_at = now
                row.updated_at = now
                await session.commit()
                return RunState.CANCELLED.value

            row.error = error.model_dump(mode="json")
            row.attempt_token = None
            row.lease_expires_at = None
            row.updated_at = now
            if retryable and row.attempt < row.max_attempts:
                ensure_transition(RunState.RUNNING, RunState.RETRYING)
                row.state = RunState.RETRYING.value
                row.next_attempt_at = now + timedelta(seconds=backoff_seconds)
                await session.commit()
                return RunState.RETRYING.value

            ensure_transition(RunState.RUNNING, RunState.FAILED)
            row.state = RunState.FAILED.value
            row.finished_at = now
            row.next_attempt_at = None
            await session.commit()
            return RunState.FAILED.value

    async def timeout_run(self, run_id: str, token: str, error: ErrorBody) -> str | None:
        now = utcnow()
        async with self._sessionmaker() as session:
            row = await session.get(AgentRunRow, run_id)
            if row is None or row.state != RunState.RUNNING.value or row.attempt_token != token:
                return None
            if row.cancel_requested:
                ensure_transition(RunState.RUNNING, RunState.CANCELLED)
                target = RunState.CANCELLED
            else:
                ensure_transition(RunState.RUNNING, RunState.TIMED_OUT)
                target = RunState.TIMED_OUT
                row.error = error.model_dump(mode="json")
            row.state = target.value
            row.attempt_token = None
            row.lease_expires_at = None
            row.finished_at = now
            row.updated_at = now
            await session.commit()
            return target.value

    async def finalize_cancelled(self, run_id: str, token: str | None = None) -> bool:
        now = utcnow()
        async with self._sessionmaker() as session:
            row = await session.get(AgentRunRow, run_id)
            if row is None or row.state in TERMINAL_STATE_VALUES:
                return False
            if not row.cancel_requested:
                return False
            if token is not None and row.attempt_token != token:
                return False
            ensure_transition(RunState(row.state), RunState.CANCELLED)
            row.state = RunState.CANCELLED.value
            row.attempt_token = None
            row.lease_expires_at = None
            row.next_attempt_at = None
            row.finished_at = now
            row.updated_at = now
            await session.commit()
            return True

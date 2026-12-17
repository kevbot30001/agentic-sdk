from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
from uuid import uuid4

from pydantic import ValidationError

from ..contracts.common import (
    REPORT_SCHEMA_VERSION,
    CollectionWindow,
    ErrorBody,
    ErrorCode,
    utcnow,
)
from ..contracts.report import ReportEnvelope
from ..contracts.run import ExecutionLimits, RunResult, RunState
from ..state_machine import TERMINAL_RUN_STATES
from ..validation import pydantic_errors
from .errors import RetryableExecutionError
from .models import AgentHandler, AgentSpec, RunContext, RunSuccessHook
from .store import AgentRunStore, RunRecord

logger = logging.getLogger(__name__)

TERMINAL_STATE_VALUES = frozenset(state.value for state in TERMINAL_RUN_STATES)


class AgentExecutor:
    """Runs accepted work in-process while the store owns durable state.

    Work survives the HTTP connection closing. A process restart is recovered
    from queued/retrying rows and from running rows whose lease has expired.
    """

    def __init__(
        self,
        spec: AgentSpec,
        handler: AgentHandler,
        store: AgentRunStore,
        *,
        lease_seconds: float = 30.0,
        retry_backoff_seconds: float = 1.0,
        on_success: RunSuccessHook | None = None,
    ) -> None:
        self.spec = spec
        self.handler = handler
        self.store = store
        self.lease_seconds = lease_seconds
        self.retry_backoff_seconds = retry_backoff_seconds
        self.on_success = on_success
        self._tasks: dict[str, asyncio.Task[None]] = {}

    async def startup(self) -> None:
        for run_id in await self.store.recoverable_run_ids():
            self.schedule(run_id)

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    def schedule(self, run_id: str) -> None:
        existing = self._tasks.get(run_id)
        if existing is not None and not existing.done():
            return
        task = asyncio.create_task(self._run_loop(run_id), name=f"agent-run-{run_id}")
        self._tasks[run_id] = task
        task.add_done_callback(lambda finished, rid=run_id: self._on_done(rid, finished))

    def cancel(self, run_id: str) -> None:
        task = self._tasks.get(run_id)
        if task is not None and not task.done():
            task.cancel()

    def _on_done(self, run_id: str, task: asyncio.Task[None]) -> None:
        if self._tasks.get(run_id) is task:
            self._tasks.pop(run_id, None)
        with contextlib.suppress(asyncio.CancelledError, Exception):
            task.exception()

    async def _finish_cancel_if_requested(self, run_id: str) -> None:
        record = await self.store.get_run(run_id)
        if record is not None and record.cancel_requested:
            await self.store.finalize_cancelled(run_id)

    async def _run_loop(self, run_id: str) -> None:
        while True:
            record = await self.store.get_run(run_id)
            if record is None or record.state in TERMINAL_STATE_VALUES:
                return
            if record.cancel_requested:
                await self.store.finalize_cancelled(run_id)
                return

            claimed = await self.store.claim_run(run_id, self.lease_seconds)
            if claimed is None:
                latest = await self.store.get_run(run_id)
                if (
                    latest is not None
                    and latest.state == RunState.RETRYING.value
                    and latest.next_attempt_at is not None
                ):
                    delay = (latest.next_attempt_at - utcnow()).total_seconds()
                    if delay > 0:
                        try:
                            await asyncio.sleep(delay)
                        except asyncio.CancelledError:
                            await self._finish_cancel_if_requested(run_id)
                            raise
                        continue
                return

            record, token = claimed
            try:
                retry_delay = await self._execute_attempt(record, token)
            except asyncio.CancelledError:
                await self._finish_cancel_if_requested(run_id)
                raise
            if retry_delay is None:
                return
            try:
                await asyncio.sleep(retry_delay)
            except asyncio.CancelledError:
                await self._finish_cancel_if_requested(run_id)
                raise

    async def _call_handler(self, ctx: RunContext) -> object:
        produced = self.handler(ctx)
        if inspect.isawaitable(produced):
            return await produced
        return produced

    async def _heartbeat_loop(
        self, run_id: str, token: str, owner_task: asyncio.Task[None] | None
    ) -> None:
        interval = max(0.05, self.lease_seconds / 3.0)
        while True:
            await asyncio.sleep(interval)
            ok = await self.store.heartbeat(run_id, token, self.lease_seconds)
            if not ok:
                if owner_task is not None:
                    owner_task.cancel()
                return

    async def _execute_attempt(self, record: RunRecord, token: str) -> float | None:
        limits = ExecutionLimits.model_validate(record.execution_limits)
        window = (
            CollectionWindow.model_validate(record.collection_window)
            if record.collection_window is not None
            else None
        )
        ctx = RunContext(
            run_id=record.id,
            instance_id=record.instance_id,
            platform_run_id=record.platform_run_id,
            operation=record.operation,
            config_revision=record.config_revision,
            config=record.config_snapshot,
            operation_input=record.operation_input,
            collection_window=window,
            execution_limits=limits,
            attempt=record.attempt,
            _store=self.store,
            _attempt_token=token,
        )
        owner_task = asyncio.current_task()
        heartbeat = asyncio.create_task(
            self._heartbeat_loop(record.id, token, owner_task),
            name=f"agent-heartbeat-{record.id}",
        )
        try:
            try:
                produced = await asyncio.wait_for(
                    self._call_handler(ctx), timeout=limits.timeout_seconds
                )
            except ValidationError as exc:
                error = ErrorBody(
                    code=ErrorCode.CONTRACT_VALIDATION_FAILED.value,
                    message="handler returned an invalid report envelope",
                    retryable=False,
                    request_id=str(uuid4()),
                    details=pydantic_errors(exc, prefix="report"),
                )
                await self.store.fail_run(
                    record.id, token, error, retryable=False, backoff_seconds=0
                )
                return None

            try:
                report = (
                    produced
                    if isinstance(produced, ReportEnvelope)
                    else ReportEnvelope.model_validate(produced)
                )
            except ValidationError as exc:
                error = ErrorBody(
                    code=ErrorCode.CONTRACT_VALIDATION_FAILED.value,
                    message="handler returned an invalid report envelope",
                    retryable=False,
                    request_id=str(uuid4()),
                    details=pydantic_errors(exc, prefix="report"),
                )
                await self.store.fail_run(
                    record.id, token, error, retryable=False, backoff_seconds=0
                )
                return None

            if report.run_id != record.id:
                error = ErrorBody(
                    code=ErrorCode.CONTRACT_VALIDATION_FAILED.value,
                    message="report.run_id must equal the wrapper run_id",
                    retryable=False,
                    request_id=str(uuid4()),
                )
                await self.store.fail_run(
                    record.id, token, error, retryable=False, backoff_seconds=0
                )
                return None

            result = RunResult(
                run_id=record.id,
                result_schema_version=REPORT_SCHEMA_VERSION,
                report=report,
                produced_at=utcnow(),
            )
            final_state = await self.store.complete_run(record.id, token, result)
            if final_state == RunState.SUCCEEDED.value and self.on_success is not None:
                try:
                    await self.on_success(ctx, result)
                except Exception:
                    logger.exception("post-success hook failed", extra={"run_id": record.id})
            logger.info(
                "run attempt completed",
                extra={
                    "run_id": record.id,
                    "attempt": record.attempt,
                    "outcome": final_state,
                },
            )
            return None
        except asyncio.CancelledError:
            latest = await self.store.get_run(record.id)
            if latest is not None and latest.cancel_requested:
                await self.store.finalize_cancelled(record.id, token)
                return None
            raise
        except TimeoutError:
            error = ErrorBody(
                code=ErrorCode.HANDLER_TIMEOUT.value,
                message=f"execution exceeded {limits.timeout_seconds} seconds",
                retryable=False,
                request_id=str(uuid4()),
            )
            await self.store.timeout_run(record.id, token, error)
            return None
        except Exception as exc:
            retryable = isinstance(exc, RetryableExecutionError)
            error = ErrorBody(
                code=ErrorCode.HANDLER_FAILED.value,
                message=str(exc) or exc.__class__.__name__,
                retryable=retryable,
                request_id=str(uuid4()),
            )
            delay = min(60.0, self.retry_backoff_seconds * (2 ** max(0, record.attempt - 1)))
            outcome = await self.store.fail_run(
                record.id,
                token,
                error,
                retryable=retryable,
                backoff_seconds=delay,
            )
            logger.exception(
                "run attempt failed",
                extra={
                    "run_id": record.id,
                    "attempt": record.attempt,
                    "retryable": retryable,
                    "outcome": outcome,
                },
            )
            return delay if outcome == RunState.RETRYING.value else None
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await heartbeat

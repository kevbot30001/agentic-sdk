from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest

from agentic_sdk.contracts import (
    ErrorBody,
    ExecutionLimits,
    RunProgress,
    RunResult,
    RunState,
    RunSubmission,
    utcnow,
)
from agentic_sdk.demo.dummy_agent import dummy_handler
from agentic_sdk.wrapper import AgentRunStore, IdempotencyConflictError, RunContext


def make_submission(
    max_attempts: int = 3,
    *,
    instance_id: str = "dummy-agent-default",
    idempotency_key: str | None = None,
    config: dict | None = None,
) -> RunSubmission:
    return RunSubmission.model_validate(
        {
            "platform_run_id": "platform-fencing",
            "instance_id": instance_id,
            "operation": "echo_report",
            "config_revision": 1,
            "config": config or {},
            "operation_input": {},
            "execution_limits": {"timeout_seconds": 10, "max_attempts": max_attempts},
            "idempotency_key": idempotency_key or f"fencing-{uuid4()}",
        }
    )


def make_result(run_id: str, report) -> RunResult:
    return RunResult.model_validate(
        {
            "run_id": run_id,
            "result_schema_version": "1.0",
            "report": report.model_dump(mode="json"),
            "produced_at": report.generated_at.isoformat(),
        }
    )


def test_superseded_attempt_cannot_publish_or_write_checkpoints(tmp_path: Path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'fencing.db'}"

    async def scenario():
        store = AgentRunStore(db_url)
        await store.initialize()
        run_id = str(uuid4())
        record, replay = await store.create_run(make_submission(max_attempts=3), run_id)
        assert replay is False
        assert record.state == RunState.QUEUED.value

        first = await store.claim_run(run_id, lease_seconds=0.05)
        assert first is not None
        first_record, first_token = first
        assert first_record.attempt == 1

        await asyncio.sleep(0.08)
        second = await store.claim_run(run_id, lease_seconds=5.0)
        assert second is not None
        second_record, second_token = second
        assert second_record.attempt == 2
        assert second_token != first_token

        ctx = RunContext(
            run_id=second_record.id,
            instance_id=second_record.instance_id,
            platform_run_id=second_record.platform_run_id,
            operation=second_record.operation,
            config_revision=second_record.config_revision,
            config=second_record.config_snapshot,
            operation_input=second_record.operation_input,
            collection_window=None,
            execution_limits=ExecutionLimits.model_validate(second_record.execution_limits),
            attempt=second_record.attempt,
            _store=store,
            _attempt_token=second_token,
        )
        report = await dummy_handler(ctx)
        result = make_result(run_id, report)

        # The old attempt is fenced: it cannot publish, progress, or checkpoint.
        assert await store.complete_run(run_id, first_token, result) is None
        assert await store.save_checkpoint(run_id, first_token, {"stale": True}) is False
        assert (
            await store.set_progress(
                run_id,
                first_token,
                RunProgress(step="collecting", message="stale", updated_at=utcnow()),
                attempt=1,
            )
            is False
        )
        assert await ctx.report_progress(
            "Collected 2 papers", step="collecting", current=2, total=3
        )
        events = await store.list_events(run_id)
        assert [event.attempt for event in events] == [2, 2]
        assert events[0].progress.message == "Building dummy report"
        assert events[-1].progress.step == "collecting"
        assert events[-1].progress.current == 2

        current = await store.get_run(run_id)
        assert current is not None
        assert current.state == RunState.RUNNING.value
        assert current.attempt_token == second_token

        assert await store.complete_run(run_id, second_token, result) == "succeeded"
        final = await store.get_run(run_id)
        assert final is not None
        assert final.state == RunState.SUCCEEDED.value
        assert final.result is not None
        await store.close()

    asyncio.run(scenario())


def test_retryable_failure_moves_to_retrying_until_attempts_exhausted(tmp_path: Path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'retry.db'}"

    async def scenario():
        store = AgentRunStore(db_url)
        await store.initialize()
        run_id = str(uuid4())
        await store.create_run(make_submission(max_attempts=2), run_id)

        first = await store.claim_run(run_id, lease_seconds=5)
        assert first is not None
        _, token1 = first
        error = ErrorBody(
            code="handler_failed",
            message="temporary",
            retryable=True,
            request_id="req-1",
        )
        outcome = await store.fail_run(run_id, token1, error, retryable=True, backoff_seconds=0.0)
        assert outcome == RunState.RETRYING.value
        await asyncio.sleep(0.01)

        second = await store.claim_run(run_id, lease_seconds=5)
        assert second is not None
        record2, token2 = second
        assert record2.attempt == 2
        outcome = await store.fail_run(run_id, token2, error, retryable=True, backoff_seconds=0.0)
        assert outcome == RunState.FAILED.value

        third = await store.claim_run(run_id, lease_seconds=5)
        assert third is None
        await store.close()

    asyncio.run(scenario())


def test_multiple_instances_of_same_agent_are_isolated(tmp_path: Path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'instances.db'}"

    async def scenario():
        store = AgentRunStore(db_url)
        await store.initialize()
        shared_key = f"shared-{uuid4()}"

        theory = make_submission(
            instance_id="research-radar-theory",
            idempotency_key=shared_key,
            config={"profile": {"label": "theory"}},
        )
        general = make_submission(
            instance_id="research-radar-general",
            idempotency_key=shared_key,
            config={"profile": {"label": "general"}},
        )

        theory_run, theory_replay = await store.create_run(theory, str(uuid4()))
        general_run, general_replay = await store.create_run(general, str(uuid4()))
        assert theory_replay is False
        assert general_replay is False
        assert theory_run.id != general_run.id
        assert theory_run.instance_id == "research-radar-theory"
        assert general_run.instance_id == "research-radar-general"
        assert theory_run.config_snapshot["profile"]["label"] == "theory"
        assert general_run.config_snapshot["profile"]["label"] == "general"

        replayed, replay = await store.create_run(theory, str(uuid4()))
        assert replay is True
        assert replayed.id == theory_run.id

        conflicting = make_submission(
            instance_id="research-radar-theory",
            idempotency_key=shared_key,
            config={"profile": {"label": "different"}},
        )
        with pytest.raises(IdempotencyConflictError):
            await store.create_run(conflicting, str(uuid4()))

        await store.close()

    asyncio.run(scenario())

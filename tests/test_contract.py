from __future__ import annotations

import asyncio
import time
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from agentic_sdk.contracts import RunSubmission
from agentic_sdk.demo import dummy_agent
from agentic_sdk.wrapper import (
    AgentRunStore,
    RetryableExecutionError,
    create_app,
)


def make_client(tmp_path: Path, handler=dummy_agent.dummy_handler, **kwargs) -> TestClient:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'runs.db'}"
    app = create_app(
        dummy_agent.spec,
        handler,
        database_url=db_url,
        retry_backoff_seconds=0.01,
        **kwargs,
    )
    return TestClient(app)


def make_payload(**overrides):
    payload = {
        "contract_version": "1.0",
        "platform_run_id": f"platform-{uuid4()}",
        "instance_id": "dummy-agent-default",
        "operation": "echo_report",
        "config_revision": 1,
        "config": {},
        "operation_input": {"note": "contract test"},
        "execution_limits": {"timeout_seconds": 5, "max_attempts": 1},
        "idempotency_key": f"idem-{uuid4()}",
    }
    payload.update(overrides)
    return payload


def wait_for(client: TestClient, run_id: str, *, target_states: set[str], timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = client.get(f"/v1/runs/{run_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["state"] in target_states:
            return last
        time.sleep(0.02)
    raise AssertionError(f"run did not reach {target_states}; last status: {last}")


def test_post_success_hook_observes_durable_result_and_skips_failed_run(tmp_path):
    observed: list[str] = []

    async def on_success(ctx, _result):
        record = await client.app.state.store.get_run(ctx.run_id)
        assert record is not None
        assert record.state == "succeeded"
        assert record.result is not None
        observed.append(ctx.run_id)

    with make_client(tmp_path, on_success=on_success) as client:
        accepted = client.post("/v1/runs", json=make_payload())
        run_id = accepted.json()["run"]["run_id"]
        wait_for(client, run_id, target_states={"succeeded"})
        deadline = time.monotonic() + 2
        while not observed and time.monotonic() < deadline:
            time.sleep(0.01)
        assert observed == [run_id]
        first_run_id = run_id

    async def broken_handler(_ctx):
        raise RuntimeError("intentional failure")

    failed_dir = tmp_path / "failed"
    failed_dir.mkdir()
    with make_client(failed_dir, handler=broken_handler, on_success=on_success) as client:
        accepted = client.post("/v1/runs", json=make_payload())
        run_id = accepted.json()["run"]["run_id"]
        wait_for(client, run_id, target_states={"failed"})
        assert observed == [first_run_id]


def test_health_manifest_and_request_id(tmp_path):
    with make_client(tmp_path) as client:
        live = client.get("/health/live", headers={"X-Request-ID": "req-test-1"})
        assert live.status_code == 200
        assert live.json() == {"status": "ok"}
        assert live.headers["X-Request-ID"] == "req-test-1"

        ready = client.get("/health/ready")
        assert ready.status_code == 200
        assert ready.json() == {"status": "ready"}
        assert ready.headers["X-Request-ID"]

        manifest = client.get("/v1/manifest").json()
        assert manifest["service_id"] == "dummy-agent"
        assert manifest["contract_version"] == "1.0"
        assert manifest["supported_operations"] == ["echo_report"]
        assert set(manifest["operation_input_schemas"]) == {"echo_report"}
        assert manifest["capabilities"]["cancellation"] is True


def test_unsupported_contract_version_fails_clearly(tmp_path):
    with make_client(tmp_path) as client:
        response = client.post(
            "/v1/config/validate",
            json={"contract_version": "999.0", "config_revision": 1, "config": {}},
        )
        assert response.status_code == 400
        error = response.json()["error"]
        assert error["code"] == "unsupported_contract_version"
        assert error["retryable"] is False
        assert "1.0" in error["message"]
        assert error["request_id"] == response.headers["X-Request-ID"]

        run_response = client.post("/v1/runs", json=make_payload(contract_version="999.0"))
        assert run_response.status_code == 400
        assert run_response.json()["error"]["code"] == "unsupported_contract_version"


def test_invalid_config_returns_field_level_422(tmp_path):
    with make_client(tmp_path) as client:
        response = client.post("/v1/runs", json=make_payload(config={"delay_seconds": -1}))
        assert response.status_code == 422
        error = response.json()["error"]
        assert error["code"] == "invalid_configuration"
        assert any(detail["field"] == "config.delay_seconds" for detail in error["details"])

        unknown = client.post("/v1/runs", json=make_payload(config={"not_a_field": True}))
        assert unknown.status_code == 422
        assert unknown.json()["error"]["code"] == "invalid_configuration"


def test_invalid_and_unsupported_operation_input(tmp_path):
    with make_client(tmp_path) as client:
        bad = client.post("/v1/runs", json=make_payload(operation_input={"note": 123}))
        assert bad.status_code == 422
        error = bad.json()["error"]
        assert error["code"] == "invalid_operation_input"
        assert any(detail["field"] == "operation_input.note" for detail in error["details"])

        unsupported = client.post("/v1/runs", json=make_payload(operation="nope"))
        assert unsupported.status_code == 400
        assert unsupported.json()["error"]["code"] == "unsupported_operation"


def test_run_is_accepted_then_succeeds_with_valid_result(tmp_path):
    with make_client(tmp_path) as client:
        response = client.post("/v1/runs", json=make_payload())
        assert response.status_code == 202
        body = response.json()
        assert body["replay"] is False
        run_id = body["run"]["run_id"]
        assert response.headers["Location"] == f"/v1/runs/{run_id}"

        status = wait_for(client, run_id, target_states={"succeeded"})
        assert status["attempt"] == 1
        assert status["result_available"] is True
        assert status["error"] is None

        seen = client.get(f"/v1/runs/{run_id}")
        assert seen.status_code == 200
        assert seen.json()["instance_id"] == "dummy-agent-default"

        result = client.get(f"/v1/runs/{run_id}/result")
        assert result.status_code == 200
        payload = result.json()
        assert payload["run_id"] == run_id
        assert payload["report"]["run_id"] == run_id
        assert payload["report"]["outcome"] == "new_results"
        assert payload["report"]["items"][0]["id"] == "dummy-agent:example-item"
        assert "dummy-agent-default" in payload["report"]["recap"]


def test_duplicate_idempotency_key_returns_same_logical_run(tmp_path):
    calls = [0]

    async def handler(ctx):
        calls[0] += 1
        return await dummy_agent.dummy_handler(ctx)

    with make_client(tmp_path, handler=handler) as client:
        payload = make_payload(config={"delay_seconds": 0.1})
        first = client.post("/v1/runs", json=payload)
        second = client.post("/v1/runs", json=payload)
        assert first.status_code == 202
        assert second.status_code == 202
        assert second.json()["replay"] is True
        assert first.json()["run"]["run_id"] == second.json()["run"]["run_id"]

        run_id = first.json()["run"]["run_id"]
        wait_for(client, run_id, target_states={"succeeded"})
        assert calls[0] == 1


def test_idempotency_key_conflict_is_409(tmp_path):
    with make_client(tmp_path) as client:
        payload = make_payload()
        first = client.post("/v1/runs", json=payload)
        assert first.status_code == 202

        conflicting = dict(payload)
        conflicting["operation_input"] = {"note": "different request"}
        response = client.post("/v1/runs", json=conflicting)
        assert response.status_code == 409
        error = response.json()["error"]
        assert error["code"] == "idempotency_conflict"
        assert error["retryable"] is False


def test_work_continues_after_http_response_returns(tmp_path):
    with make_client(tmp_path) as client:
        payload = make_payload(config={"delay_seconds": 0.25})
        started = time.monotonic()
        response = client.post("/v1/runs", json=payload)
        elapsed = time.monotonic() - started
        assert response.status_code == 202
        assert elapsed < 0.2, "submission should return before the work finishes"
        run_id = response.json()["run"]["run_id"]
        status = wait_for(client, run_id, target_states={"succeeded"})
        assert status["result_available"] is True


def test_cancel_acceptance_is_distinct_from_termination(tmp_path):
    with make_client(tmp_path) as client:
        payload = make_payload(config={"delay_seconds": 5})
        accepted = client.post("/v1/runs", json=payload)
        assert accepted.status_code == 202
        run_id = accepted.json()["run"]["run_id"]
        wait_for(client, run_id, target_states={"running"})

        cancel = client.post(f"/v1/runs/{run_id}/cancel")
        assert cancel.status_code == 202
        cancel_body = cancel.json()
        assert cancel_body["cancel_requested"] is True
        assert cancel_body["state"] in {"queued", "running"}

        final = wait_for(client, run_id, target_states={"cancelled"})
        assert final["cancel_requested"] is True
        assert final["cancel_requested_at"] is not None
        assert final["finished_at"] is not None

        result = client.get(f"/v1/runs/{run_id}/result")
        assert result.status_code == 409
        assert result.json()["error"]["code"] == "run_not_successful"

        again = client.post(f"/v1/runs/{run_id}/cancel")
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "run_not_cancellable"


def test_retryable_handler_error_retries_until_success(tmp_path):
    calls = [0]

    async def handler(ctx):
        calls[0] += 1
        if calls[0] == 1:
            raise RetryableExecutionError("temporary upstream failure")
        return await dummy_agent.dummy_handler(ctx)

    with make_client(tmp_path, handler=handler) as client:
        payload = make_payload(execution_limits={"timeout_seconds": 5, "max_attempts": 2})
        response = client.post("/v1/runs", json=payload)
        run_id = response.json()["run"]["run_id"]
        status = wait_for(client, run_id, target_states={"succeeded"})
        assert calls[0] == 2
        assert status["attempt"] == 2


def test_non_retryable_handler_error_fails_run(tmp_path):
    async def handler(ctx):
        raise ValueError("deterministic failure")

    with make_client(tmp_path, handler=handler) as client:
        payload = make_payload(execution_limits={"timeout_seconds": 5, "max_attempts": 3})
        response = client.post("/v1/runs", json=payload)
        run_id = response.json()["run"]["run_id"]
        status = wait_for(client, run_id, target_states={"failed"})
        assert status["error"]["code"] == "handler_failed"
        assert status["error"]["retryable"] is False
        assert status["attempt"] == 1


def test_invalid_report_fails_contract_validation(tmp_path):
    async def handler(ctx):
        return {
            "run_id": ctx.run_id,
            "title": "Broken",
            "outcome": "no_new_results",
            "recap": "Missing coverage and generated_at.",
        }

    with make_client(tmp_path, handler=handler) as client:
        response = client.post("/v1/runs", json=make_payload())
        run_id = response.json()["run"]["run_id"]
        status = wait_for(client, run_id, target_states={"failed"})
        assert status["error"]["code"] == "contract_validation_failed"
        assert status["error"]["details"]


def test_queued_run_recovers_after_restart(tmp_path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'runs.db'}"
    run_id = str(uuid4())

    async def seed():
        store = AgentRunStore(db_url)
        await store.initialize()
        submission = RunSubmission.model_validate(make_payload(idempotency_key="recover-key-0001"))
        record, replay = await store.create_run(submission, run_id)
        assert replay is False
        await store.close()
        return record.id

    seeded_run_id = asyncio.run(seed())
    assert seeded_run_id == run_id

    calls = [0]

    async def handler(ctx):
        calls[0] += 1
        return await dummy_agent.dummy_handler(ctx)

    app = create_app(
        dummy_agent.spec,
        handler,
        database_url=db_url,
        retry_backoff_seconds=0.01,
    )
    with TestClient(app) as client:
        status = wait_for(client, run_id, target_states={"succeeded"})
        assert status["result_available"] is True
        assert calls[0] == 1


def test_run_timeout_ends_in_timed_out_state(tmp_path):
    async def slow(ctx):
        await asyncio.sleep(2)
        return await dummy_agent.dummy_handler(ctx)

    app = create_app(
        dummy_agent.spec,
        slow,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'slow.db'}",
        retry_backoff_seconds=0.01,
    )
    with TestClient(app) as client:
        response = client.post(
            "/v1/runs",
            json=make_payload(execution_limits={"timeout_seconds": 1, "max_attempts": 1}),
        )
        run_id = response.json()["run"]["run_id"]
        status = wait_for(client, run_id, target_states={"timed_out"}, timeout=5)
        assert status["error"]["code"] == "handler_timeout"

        result = client.get(f"/v1/runs/{run_id}/result")
        assert result.status_code == 409
        assert result.json()["error"]["code"] == "run_not_successful"


def test_manifest_config_example_must_match_schema():
    import pytest
    from pydantic import ValidationError

    from agentic_sdk.contracts import Capabilities, Manifest

    base = dict(
        service_id="example-agent",
        implementation_version="1",
        contract_version="1.0",
        supported_operations=["run"],
        config_schema={
            "type": "object",
            "required": ["topic"],
            "properties": {"topic": {"type": "string"}},
        },
        operation_input_schemas={"run": {"type": "object"}},
        capabilities=Capabilities(),
    )
    assert Manifest(**base, config_example={"topic": "x"}).config_example == {"topic": "x"}
    with pytest.raises(ValidationError):
        Manifest(**base, config_example={"topic": 3})

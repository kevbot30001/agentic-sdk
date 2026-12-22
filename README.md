# agentic-sdk

Shared contracts, agent wrapper, report validation, and model adapter for
the Agentic platform. Agent services import this package so their HTTP surface,
report format, and error semantics stay identical.

## What exists in this scaffold

- **Contract models and JSON Schema generation** (`agentic_sdk.contracts`):
  - Standard agent manifest, configuration validation, run submission/status,
    cancellation, and result envelopes.
  - Versioned report envelope with coverage, outcomes, items, evidence, and
    warning/outcome consistency rules.
  - Stable error envelope with field-level details.
- **Run state machine** (`agentic_sdk.state_machine`):
  - `queued -> running -> retrying | succeeded | failed | cancelled | timed_out`.
  - Report outcomes (`new_results`, `no_new_results`, `partial`) are separate from
    execution states.
- **Agent wrapper** (`agentic_sdk.wrapper`):
  - FastAPI endpoints: `/health/live`, `/health/ready`, `/v1/manifest`,
    `/v1/config/validate`, `/v1/runs`, `/v1/runs/{id}`, `/v1/runs/{id}/cancel`,
    `/v1/runs/{id}/result`.
  - Durable SQL-backed acceptance and common idempotency behavior.
  - Background execution after the HTTP response returns.
  - Execution leases, heartbeats, retry handling, cancellation, and an attempt
    token that fences stale workers from publishing results or writing checkpoints.
  - Progress and checkpoint hooks on `RunContext`.
  - Validation of the handler's returned report before a run becomes `succeeded`.
- **Agent type vs service instance**: manifest `service_id` is the agent type
  (e.g. `research-radar`); run submissions include `instance_id` (e.g.
  `research-radar-theory`). Idempotency keys are scoped per instance, and
  handlers can scope dedup/checkpoint state by `RunContext.instance_id`.
- **Dummy agent** (`agentic_sdk.demo.dummy_agent`):
  - Fixed valid report, no external calls, usable for platform plumbing tests.
- **Pages** (`agentic_sdk.ui`): an agent can draw its own workspace, Today tile and
  Markdown export with a shared kit; the platform frames and cleans them. See
  `docs/ui.md`.
- **Model adapter**: bounded OpenAI-compatible Chat Completions or Responses
  calls with JSON validation, retry/concurrency limits, and usage tracking.
  It can read an existing provider TOML config such as SoCLaaS; the intended
  endpoint still needs a credentialed compatibility probe.

## What is planned, not implemented here

- A credentialed compatibility probe of the intended model endpoint.
- Versioned migrations for the wrapper store. The scaffold currently creates its
  SQLAlchemy metadata directly; the deployment target is PostgreSQL.
- Bounded repair attempts for report validation failures. Validation failures
  currently end the run as `failed` with `contract_validation_failed`.
- Endpoint authentication. Agent APIs must remain on the private deployment
  network and are not exposed through Caddy.

## Local commands

```bash
uv sync
uv run pytest
make check          # ruff + format check + tests
make contract-test  # contract and report tests
```

Run the dummy agent locally:

```bash
AGENTIC_RUN_DATABASE_URL=sqlite+aiosqlite:///./agent_runs.db \
  uv run uvicorn agentic_sdk.demo.dummy_agent:app --port 8080
```

## Contracts and compatibility

- `contract_version` is currently `1.0`.
- Requests with an unsupported contract version fail with HTTP 400 and error code
  `unsupported_contract_version`.
- Unknown fields are rejected by the contract models.
- All timestamps must be timezone-aware; API values are UTC (`Z`/offset form).
- Every run names the configured service `instance_id`; the manifest
  `service_id` is the implementation type. Two instances of one agent type can
  share a wrapper/database without colliding on idempotency, config snapshots,
  or checkpoints.
- Run state is execution status. Report outcome is produced only in a successful
  result and must not be used to disguise execution failures.
- `new_results` requires items and complete coverage with no warnings.
- `no_new_results` requires no items and no failed sources/warnings.
- `partial` requires at least one failed source or warning.
- Paper items must declare `analysis_level` (`metadata_only`, `abstract_only`, or
  `full_text`), making abstract-only and full-text analysis distinguishable.
- Checkpoints are written through the wrapper with the active attempt token; a
  superseded attempt cannot overwrite them.

## Error envelope

```json
{
  "error": {
    "code": "invalid_configuration",
    "message": "configuration does not satisfy the service schema",
    "retryable": false,
    "request_id": "…",
    "details": [
      {"field": "config.profile.skills[0]", "message": "…", "code": "type"}
    ]
  }
}
```

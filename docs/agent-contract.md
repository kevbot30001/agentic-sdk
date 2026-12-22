# Standard agent HTTP contract

Contract version: **`1.0`**. Every agent uses this surface through
`agentic_sdk.wrapper.create_app`. Agent APIs are private to the deployment
network and must not be routed through Caddy or exposed publicly.

## Agent type vs service instance

```
agent type: research-radar
  one image, one manifest, one private API
  |
  +-- service instance: research-radar-theory
  |     own config revisions, schedule, runs, reports, Telegram bot,
  |     dedup/checkpoint scope
  |
  +-- service instance: research-radar-general
        own config revisions, schedule, runs, reports, Telegram bot,
        dedup/checkpoint scope
```

The manifest's `service_id` identifies the **agent type** (the implementation).
A platform service ID identifies a **configured instance** of that type. The
platform sends the instance ID with each run so one running agent can serve
multiple instances without mixing their state.

## Endpoints

| Method | Path | Success | Request | Response |
| --- | --- | --- | --- | --- |
| GET | `/health/live` | 200 | — | `{"status":"ok"}` |
| GET | `/health/ready` | 200 | — | `{"status":"ready"}`; 503 `not_ready` |
| GET | `/v1/manifest` | 200 | — | `Manifest` |
| POST | `/v1/config/validate` | 200 | `ConfigValidateRequest` | `{"valid":true}`; invalid → 422 |
| POST | `/v1/runs` | 202 | `RunSubmission` | `RunAcceptedResponse` |
| GET | `/v1/runs/{id}` | 200 | — | `RunStatus` |
| POST | `/v1/runs/{id}/cancel` | 202 | — | `CancelResponse` |
| GET | `/v1/runs/{id}/result` | 200 | — | `RunResult`; not ready/failed → 409 |

An agent with its own pages (optional, see [ui.md](ui.md)) also has:

| Method | Path | Success | Request | Response |
| --- | --- | --- | --- | --- |
| POST | `/v1/ui/view/{tab}` | 200 | `UiRequest` | `UiPage` (`html`); unknown tab → 404 |
| POST | `/v1/ui/widget` | 200 | `UiWidgetRequest` | `UiWidget` (`html`, `attention`) |
| POST | `/v1/ui/markdown` | 200 | `UiRequest` | `UiMarkdown` |
| POST | `/v1/ui/digest` | 200 | `UiRequest` | `UiDigest` (`html`, `save`): the Telegram recap |
| GET | `/v1/ui/stylesheet` | 200 | — | CSS |

Every response includes `X-Request-ID` (client supplied or generated). Error
responses use the envelope below. `RunStatus` also returns the `instance_id`
that submitted the run.

## Manifest

`GET /v1/manifest` returns:

- `service_id`: stable agent type identifier (`^[a-z][a-z0-9-]{1,62}$`), not a
  configured instance ID.
- `implementation_version`: agent implementation version.
- `contract_version`: currently `1.0`.
- `supported_operations`: non-empty unique list of operation names.
- `config_schema`: JSON Schema (Draft 2020-12) for non-secret preferences.
- `config_schema_version`: schema compatibility version (currently `1.0`).
- `operation_input_schemas`: map with exactly the supported operation keys.
- `result_schema_version`: report/result schema version (`1.0`).
- `capabilities`: booleans for `cancellation`, `checkpointing`, `progress`.
- `ui` (optional): the agent's tabs, the data each one needs, tile sizes, run stages per
  operation, optional keys and private fields. Without it the platform shows its default
  workspace. A platform from before this field rejects the manifest, so update the
  platform before, or together with, an agent that has pages.

## Run submission

`POST /v1/runs` accepts:

| Field | Type | Notes |
| --- | --- | --- |
| `contract_version` | string | Required; unsupported → 400 `unsupported_contract_version` |
| `platform_run_id` | string | Platform-side run identity |
| `instance_id` | string | Configured service instance ID; scopes config, dedup, checkpoints, and idempotency |
| `operation` | string | Must be declared in the manifest |
| `config_revision` | integer ≥ 1 | Platform revision pinned to this run |
| `config` | object | Resolved non-secret snapshot; stored unchanged for the run |
| `operation_input` | object | Validated against the operation input schema |
| `collection_window` | object or null | `start`/`end` timezone-aware timestamps; end > start |
| `execution_limits` | object | `timeout_seconds` (1–86400), `max_attempts` (1–10), `max_model_calls`, `max_tool_calls`, `max_artifact_bytes` |
| `idempotency_key` | string, 8–200 chars | Stable logical request key |

Behavior:

- **202 only after durable acceptance.** The run row is committed first; the
  HTTP handler then schedules background execution and returns.
- **Idempotency.** Keys are scoped per `(instance_id, idempotency_key)`. The
  same key with the same normalized request (everything except
  `idempotency_key`) returns the same logical run with `replay: true`. The same
  key for the same instance with a different request returns 409
  `idempotency_conflict` with the existing run ID in the message. Two different
  instances may reuse the same key without colliding.
- **Validation.** Invalid configuration → 422 `invalid_configuration` with
  `details[].field` paths such as `config.profile.skills[0]`. Invalid operation
  input → 422 `invalid_operation_input`. Unknown operation → 400
  `unsupported_operation`.
- **Connection loss.** Work runs in a background task tied to durable state, not
  the HTTP connection. Queued/retrying rows and expired-lease running rows are
  recovered at wrapper startup.
- **Pinned snapshot.** Each run keeps the `config` snapshot and revision it was
  accepted with; later configuration revisions do not alter it.
- **Instance scope.** `RunContext.instance_id` is available to handlers. Agent
  code that keeps service state, deduplication records, or checkpoints must
  scope them by `instance_id`; two instances of the same agent type can then
  share one container and database without hiding each other's results.

## Input the platform adds

An operation that declares one of these properties in its input schema receives it on every
run. The schemas are `FEEDBACK_SCHEMA` and `TRACKED_SCHEMA` in `agentic_sdk.contracts`.

| Property | What it holds |
| --- | --- |
| `feedback` | Items of this service the reader liked or turned down (`Feedback`) |
| `tracked` | Items on the reader's tracker, with status and deadline |

The value is computed once per run and stored with it, so a repeated dispatch sends the
same bytes.

## Run state machine

States: `queued`, `running`, `retrying`, `succeeded`, `failed`, `cancelled`,
`timed_out`. Report outcomes (`new_results`, `no_new_results`, `partial`) are
separate from execution state.

Allowed transitions:

- `queued` → `running`, `cancelled`, `failed`
- `running` → `retrying`, `succeeded`, `failed`, `cancelled`, `timed_out`, or
  `running` again when a stalled attempt is superseded
- `retrying` → `running`, `failed`, `cancelled`, `timed_out`
- Terminal: `succeeded`, `failed`, `cancelled`, `timed_out`

Cancellation:

- `POST /v1/runs/{id}/cancel` records persistent `cancel_requested` intent and
  returns 202 immediately. Acceptance is distinct from confirmed termination.
- The run remains in its current non-terminal state until the handler stops and
  the cancellation is finalized; `GET /v1/runs/{id}` reports the final
  `cancelled` state. Already-terminal runs return 409 `run_not_cancellable`.
- An accepted cancellation prevents a concurrently finishing handler from
  publishing a result.
- A run that is cancelled, failed, or timed out has no report result; result
  retrieval returns 409 `run_not_successful`.

Fencing and leases:

- Each attempt gets a fresh random attempt token and a lease extended by a
  heartbeat. Completing, failing, timing out, writing progress, or saving
  checkpoints requires the active token and a non-cancelled run.
- If a lease expires, a new attempt may claim the run with a new token. The old
  attempt can no longer publish results or overwrite checkpoints.
- Shutdown/recovery is at-least-once; handlers should use `ctx.load_checkpoint()`
  / `save_checkpoint()` for expensive idempotent work.

Retries:

- Handler errors are terminal `failed` unless the handler raises
  `RetryableExecutionError`. Retryable failures move to `retrying` while
  `attempt < max_attempts`, with bounded exponential backoff.
- Timeouts move to `timed_out` (not retried by the wrapper).
- Report validation failures move to `failed` with
  `contract_validation_failed` and field details. Bounded repair is planned.
- Retry ownership is documented in `agentic-platform/docs/scheduling.md`.

## Result

`GET /v1/runs/{id}/result` returns 200 only when `state == succeeded` and the
stored report re-validates:

```json
{
  "run_id": "...",
  "result_schema_version": "1.0",
  "report": { "...": "ReportEnvelope" },
  "produced_at": "2026-12-15T00:00:00Z"
}
```

The report's `run_id` must equal the wrapper run ID. Validation happens before a
run is marked `succeeded`.

## Error envelope

```json
{
  "error": {
    "code": "invalid_configuration",
    "message": "configuration does not satisfy the service schema",
    "retryable": false,
    "request_id": "…",
    "details": [
      {"field": "config.profile.skills[0]", "message": "…", "code": "minItems"}
    ]
  }
}
```

Stable codes include: `invalid_request`, `unsupported_contract_version`,
`invalid_configuration`, `invalid_operation_input`, `unsupported_operation`,
`idempotency_conflict`, `run_not_found`, `run_not_cancellable`,
`result_not_ready`, `run_not_successful`, `handler_failed`, `handler_timeout`,
`attempt_limit_exhausted`, `contract_validation_failed`, `internal_error`,
`not_found`, `not_implemented`.

## Persistence note for the scaffold

The wrapper store uses SQLAlchemy async models; tests use SQLite in a temporary
file and Compose points agents at PostgreSQL. The scaffold calls
`Base.metadata.create_all` at startup. Versioned migrations for the wrapper store
are required before production deployment.

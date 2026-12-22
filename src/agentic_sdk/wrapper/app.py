from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..contracts.common import (
    ErrorCode,
    ErrorResponse,
    FieldError,
    HealthResponse,
    error_envelope,
    utcnow,
)
from ..contracts.manifest import (
    ConfigValidateRequest,
    ConfigValidateResponse,
    Manifest,
)
from ..contracts.run import (
    CancelResponse,
    RunAcceptedResponse,
    RunEvent,
    RunResult,
    RunState,
    RunStatus,
    RunSubmission,
)
from ..validation import json_schema_errors, pydantic_errors
from .errors import AgentError, IdempotencyConflictError
from .executor import AgentExecutor
from .models import AgentHandler, AgentSpec, RunSuccessHook
from .store import AgentRunStore, RunRecord
from .ui_routes import add_ui_routes

logger = logging.getLogger(__name__)

DEFAULT_RUN_DATABASE_URL = "sqlite+aiosqlite:///./agent_runs.db"


def _status_from_record(record: RunRecord) -> RunStatus:
    from ..contracts.common import ErrorBody
    from ..contracts.run import RunProgress

    return RunStatus(
        run_id=record.id,
        instance_id=record.instance_id,
        platform_run_id=record.platform_run_id,
        operation=record.operation,
        config_revision=record.config_revision,
        state=RunState(record.state),
        cancel_requested=record.cancel_requested,
        cancel_requested_at=record.cancel_requested_at,
        attempt=record.attempt,
        max_attempts=record.max_attempts,
        progress=(
            RunProgress.model_validate(record.progress) if record.progress is not None else None
        ),
        result_available=record.result is not None,
        error=ErrorBody.model_validate(record.error) if record.error is not None else None,
        created_at=record.created_at,
        updated_at=record.updated_at,
        started_at=record.started_at,
        finished_at=record.finished_at,
    )


def create_app(
    spec: AgentSpec,
    handler: AgentHandler,
    *,
    store: AgentRunStore | None = None,
    database_url: str | None = None,
    lease_seconds: float = 30.0,
    retry_backoff_seconds: float = 1.0,
    on_success: RunSuccessHook | None = None,
) -> FastAPI:
    manifest = Manifest.model_validate(spec.manifest().model_dump(mode="json"))
    run_store = store or AgentRunStore(
        database_url or os.environ.get("AGENTIC_RUN_DATABASE_URL", DEFAULT_RUN_DATABASE_URL)
    )
    executor = AgentExecutor(
        spec,
        handler,
        run_store,
        lease_seconds=lease_seconds,
        retry_backoff_seconds=retry_backoff_seconds,
        on_success=on_success,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.ready = False
        await run_store.initialize()
        await executor.startup()
        app.state.ready = True
        try:
            yield
        finally:
            app.state.ready = False
            await executor.shutdown()
            await run_store.close()

    app = FastAPI(
        title=f"Agentic agent: {spec.service_id}",
        version=spec.implementation_version,
        lifespan=lifespan,
    )
    app.state.spec = spec
    app.state.manifest = manifest
    app.state.store = run_store
    app.state.executor = executor
    app.state.ready = False

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or str(uuid4())
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    def error_response(
        request: Request,
        status_code: int,
        code: ErrorCode | str,
        message: str,
        *,
        retryable: bool = False,
        details: list[FieldError] | None = None,
        headers: dict[str, str] | None = None,
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None) or str(uuid4())
        all_headers = {"X-Request-ID": request_id}
        if headers:
            all_headers.update(headers)
        return JSONResponse(
            status_code=status_code,
            content=error_envelope(
                request_id=request_id,
                code=code,
                message=message,
                retryable=retryable,
                details=details,
            ),
            headers=all_headers,
        )

    @app.exception_handler(AgentError)
    async def agent_error_handler(request: Request, exc: AgentError) -> JSONResponse:
        return error_response(
            request,
            exc.status_code,
            exc.code,
            exc.message,
            retryable=exc.retryable,
            details=exc.details,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = [
            FieldError(
                field=".".join(str(part) for part in err.get("loc", ()) if part != "body") or "$",
                message=err.get("msg", "invalid value"),
                code=err.get("type", "validation_error"),
            )
            for err in exc.errors()
        ]
        return error_response(
            request,
            422,
            ErrorCode.INVALID_REQUEST,
            "request body or parameters do not match the contract",
            details=details,
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = ErrorCode.NOT_FOUND if exc.status_code == 404 else ErrorCode.INVALID_REQUEST
        return error_response(request, exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None) or str(uuid4())
        logger.exception("unhandled agent wrapper error", extra={"request_id": request_id})
        return error_response(
            request,
            500,
            ErrorCode.INTERNAL_ERROR,
            "unexpected internal error",
            retryable=True,
        )

    def check_contract_version(version: str) -> None:
        if version != manifest.contract_version:
            raise AgentError(
                400,
                ErrorCode.UNSUPPORTED_CONTRACT_VERSION,
                (
                    f"unsupported contract_version {version!r}; "
                    f"this service supports {manifest.contract_version!r}"
                ),
            )

    def validate_config(config: dict) -> None:
        errors = json_schema_errors(config, manifest.config_schema, prefix="config")
        if errors:
            raise AgentError(
                422,
                ErrorCode.INVALID_CONFIGURATION,
                "configuration does not satisfy the service schema",
                details=errors,
            )

    def validate_operation_input(operation: str, payload: dict) -> None:
        schema = manifest.operation_input_schemas.get(operation)
        if schema is None:
            raise AgentError(
                400,
                ErrorCode.UNSUPPORTED_OPERATION,
                f"unsupported operation {operation!r}",
                details=[
                    FieldError(
                        field="operation",
                        message=(
                            "supported operations: " + ", ".join(manifest.supported_operations)
                        ),
                        code="unsupported_operation",
                    )
                ],
            )
        errors = json_schema_errors(payload, schema, prefix="operation_input")
        if errors:
            raise AgentError(
                422,
                ErrorCode.INVALID_OPERATION_INPUT,
                "operation input does not satisfy the operation schema",
                details=errors,
            )

    @app.get("/health/live", response_model=HealthResponse, tags=["health"])
    async def live() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get("/health/ready", response_model=HealthResponse, tags=["health"])
    async def ready() -> HealthResponse | JSONResponse:
        try:
            await run_store.ping()
        except Exception:
            logger.exception("readiness check failed")
            return JSONResponse(
                status_code=503,
                content=HealthResponse(status="not_ready").model_dump(mode="json"),
            )
        return HealthResponse(status="ready")

    @app.get("/v1/manifest", response_model=Manifest, tags=["contract"])
    async def get_manifest() -> Manifest:
        return manifest

    @app.post(
        "/v1/config/validate",
        response_model=ConfigValidateResponse,
        responses={422: {"model": ErrorResponse}, 400: {"model": ErrorResponse}},
        tags=["contract"],
    )
    async def validate_config_endpoint(
        payload: ConfigValidateRequest,
    ) -> ConfigValidateResponse:
        check_contract_version(payload.contract_version)
        validate_config(payload.config)
        return ConfigValidateResponse(valid=True)

    @app.post(
        "/v1/runs",
        status_code=202,
        response_model=RunAcceptedResponse,
        responses={
            400: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
            422: {"model": ErrorResponse},
        },
        tags=["runs"],
    )
    async def submit_run(payload: RunSubmission) -> JSONResponse:
        check_contract_version(payload.contract_version)
        validate_operation_input(payload.operation, payload.operation_input)
        validate_config(payload.config)

        run_id = str(uuid4())
        try:
            record, replay = await run_store.create_run(payload, run_id)
        except IdempotencyConflictError as exc:
            raise AgentError(
                409,
                ErrorCode.IDEMPOTENCY_CONFLICT,
                (
                    "idempotency_key was already used with a different request; "
                    f"existing run is {exc.existing_run_id}"
                ),
            ) from None

        executor.schedule(record.id)
        body = RunAcceptedResponse(run=_status_from_record(record), replay=replay)
        return JSONResponse(
            status_code=202,
            content=body.model_dump(mode="json"),
            headers={"Location": f"/v1/runs/{record.id}"},
        )

    @app.get(
        "/v1/runs/{run_id}",
        response_model=RunStatus,
        responses={404: {"model": ErrorResponse}},
        tags=["runs"],
    )
    async def get_run(run_id: str) -> RunStatus:
        record = await run_store.get_run(run_id)
        if record is None:
            raise AgentError(404, ErrorCode.RUN_NOT_FOUND, f"run {run_id!r} was not found")
        return _status_from_record(record)

    @app.get(
        "/v1/runs/{run_id}/events",
        response_model=list[RunEvent],
        responses={404: {"model": ErrorResponse}},
        tags=["runs"],
    )
    async def get_run_events(run_id: str) -> list[RunEvent]:
        if await run_store.get_run(run_id) is None:
            raise AgentError(404, ErrorCode.RUN_NOT_FOUND, f"run {run_id!r} was not found")
        return await run_store.list_events(run_id)

    @app.post(
        "/v1/runs/{run_id}/cancel",
        status_code=202,
        response_model=CancelResponse,
        responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
        tags=["runs"],
    )
    async def cancel_run(run_id: str) -> CancelResponse:
        record, accepted = await run_store.request_cancel(run_id)
        if record is None:
            raise AgentError(404, ErrorCode.RUN_NOT_FOUND, f"run {run_id!r} was not found")
        if not accepted:
            raise AgentError(
                409,
                ErrorCode.RUN_NOT_CANCELLABLE,
                f"run {run_id!r} is already in terminal state {record.state!r}",
            )
        executor.cancel(run_id)
        return CancelResponse(
            run_id=run_id,
            state=RunState(record.state),
            cancel_requested=True,
            accepted_at=utcnow(),
            message=(
                f"Cancellation accepted. Final termination is reported by GET /v1/runs/{run_id}."
            ),
        )

    @app.get(
        "/v1/runs/{run_id}/result",
        response_model=RunResult,
        responses={
            404: {"model": ErrorResponse},
            409: {"model": ErrorResponse},
        },
        tags=["runs"],
    )
    async def get_run_result(run_id: str) -> RunResult:
        record = await run_store.get_run(run_id)
        if record is None:
            raise AgentError(404, ErrorCode.RUN_NOT_FOUND, f"run {run_id!r} was not found")
        state = RunState(record.state)
        if state == RunState.SUCCEEDED:
            if record.result is None:
                raise AgentError(
                    409,
                    ErrorCode.RESULT_NOT_READY,
                    "run is marked succeeded but no validated result is stored",
                    retryable=True,
                )
            try:
                return RunResult.model_validate(record.result)
            except ValidationError as exc:
                raise AgentError(
                    500,
                    ErrorCode.INTERNAL_ERROR,
                    "stored result failed re-validation",
                    retryable=False,
                    details=pydantic_errors(exc, prefix="result"),
                ) from None
        if state in {RunState.FAILED, RunState.CANCELLED, RunState.TIMED_OUT}:
            raise AgentError(
                409,
                ErrorCode.RUN_NOT_SUCCESSFUL,
                f"run ended in state {state.value!r} and has no report result",
            )
        raise AgentError(
            409,
            ErrorCode.RESULT_NOT_READY,
            f"run is in state {state.value!r}; result is not ready",
            retryable=True,
        )

    if spec.ui is not None:
        add_ui_routes(app, spec.ui)

    return app

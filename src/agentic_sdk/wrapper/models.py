from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..contracts.common import CONTRACT_VERSION, CollectionWindow, utcnow
from ..contracts.manifest import Capabilities, Manifest
from ..contracts.report import ReportEnvelope
from ..contracts.run import ExecutionLimits, RunProgress, RunResult

if TYPE_CHECKING:
    from ..ui import ServiceUI
    from .store import AgentRunStore


@dataclass(frozen=True, slots=True)
class AgentSpec:
    service_id: str
    implementation_version: str
    config_schema: dict[str, Any]
    supported_operations: list[str]
    operation_input_schemas: dict[str, dict[str, Any]]
    config_schema_version: str = "1.0"
    capabilities: Capabilities = field(default_factory=Capabilities)
    contract_version: str = CONTRACT_VERSION
    title: str | None = None
    description: str | None = None
    config_example: dict[str, Any] | None = None
    ui: ServiceUI | None = None

    def manifest(self) -> Manifest:
        return Manifest(
            service_id=self.service_id,
            implementation_version=self.implementation_version,
            contract_version=self.contract_version,
            supported_operations=self.supported_operations,
            config_schema=self.config_schema,
            config_schema_version=self.config_schema_version,
            operation_input_schemas=self.operation_input_schemas,
            capabilities=self.capabilities,
            title=self.title,
            description=self.description,
            config_example=self.config_example,
            ui=self.ui.describe() if self.ui is not None else None,
        )


@dataclass(slots=True)
class RunContext:
    run_id: str
    instance_id: str
    platform_run_id: str
    operation: str
    config_revision: int
    config: dict[str, Any]
    operation_input: dict[str, Any]
    collection_window: CollectionWindow | None
    execution_limits: ExecutionLimits
    attempt: int
    _store: AgentRunStore
    _attempt_token: str

    async def report_progress(
        self,
        message: str,
        *,
        step: str | None = None,
        current: int | None = None,
        total: int | None = None,
    ) -> bool:
        progress = RunProgress(
            step=step,
            message=message,
            current=current,
            total=total,
            updated_at=utcnow(),
        )
        return await self._store.set_progress(
            self.run_id, self._attempt_token, progress, attempt=self.attempt
        )

    async def load_checkpoint(self) -> dict[str, Any] | None:
        return await self._store.load_checkpoint(self.run_id, self._attempt_token)

    async def save_checkpoint(self, checkpoint: dict[str, Any]) -> bool:
        return await self._store.save_checkpoint(self.run_id, self._attempt_token, checkpoint)

    async def is_cancel_requested(self) -> bool:
        return await self._store.is_cancel_requested(self.run_id)


AgentHandler = Callable[
    [RunContext],
    ReportEnvelope | dict[str, Any] | Awaitable[ReportEnvelope | dict[str, Any]],
]

# Called only after the wrapper durably commits a successful result. This is
# advisory: a failed callback must not turn a stored result into a failed run.
RunSuccessHook = Callable[[RunContext, RunResult], Awaitable[None]]

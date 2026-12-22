from __future__ import annotations

from typing import Any

from pydantic import Field, model_validator

from .common import CONTRACT_VERSION, REPORT_SCHEMA_VERSION, SERVICE_ID_PATTERN, AgentModel
from .ui import UiDescription


class Capabilities(AgentModel):
    cancellation: bool = True
    checkpointing: bool = True
    progress: bool = True


class Manifest(AgentModel):
    service_id: str = Field(pattern=SERVICE_ID_PATTERN)
    implementation_version: str = Field(min_length=1)
    contract_version: str
    supported_operations: list[str] = Field(min_length=1)
    config_schema: dict[str, Any]
    config_schema_version: str = Field(default="1.0", min_length=1)
    operation_input_schemas: dict[str, dict[str, Any]]
    result_schema_version: str = REPORT_SCHEMA_VERSION
    capabilities: Capabilities
    # Optional, for the platform's "Add a service" form: a human name, a one-line
    # description, and a complete example configuration that validates against
    # ``config_schema`` (a starting point, never personal data).
    title: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    config_example: dict[str, Any] | None = None
    # Optional: the agent's own pages. Without it the platform shows a default workspace.
    ui: UiDescription | None = None

    @property
    def primary_operation(self) -> str:
        """What a plain "Run", a schedule or a global run starts."""
        named = self.ui.primary_operation if self.ui else None
        return named or self.supported_operations[0]

    @model_validator(mode="after")
    def _operations_are_consistent(self) -> Manifest:
        operations = self.supported_operations
        if len(set(operations)) != len(operations):
            raise ValueError("supported_operations must not contain duplicates")
        if set(operations) != set(self.operation_input_schemas):
            raise ValueError("operation_input_schemas keys must match supported_operations exactly")
        if self.ui is not None:
            if self.ui.primary_operation not in {None, *operations}:
                raise ValueError("ui.primary_operation must be a supported operation")
            if self.ui.message is not None and self.ui.message.operation not in operations:
                raise ValueError("ui.message.operation must be a supported operation")
        if self.config_example is not None:
            from jsonschema import Draft202012Validator

            errors = sorted(
                Draft202012Validator(self.config_schema).iter_errors(self.config_example),
                key=lambda error: list(error.path),
            )
            if errors:
                raise ValueError(
                    "config_example does not satisfy config_schema: " + errors[0].message[:200]
                )
        return self


class ConfigValidateRequest(AgentModel):
    contract_version: str = CONTRACT_VERSION
    config_revision: int = Field(ge=1)
    config: dict[str, Any]


class ConfigValidateResponse(AgentModel):
    valid: bool = True

from __future__ import annotations

from typing import Any

from pydantic import Field, model_validator

from .common import CONTRACT_VERSION, REPORT_SCHEMA_VERSION, AgentModel


class Capabilities(AgentModel):
    cancellation: bool = True
    checkpointing: bool = True
    progress: bool = True


class Manifest(AgentModel):
    service_id: str = Field(pattern=r"^[a-z][a-z0-9-]{1,62}$")
    implementation_version: str = Field(min_length=1)
    contract_version: str
    supported_operations: list[str] = Field(min_length=1)
    config_schema: dict[str, Any]
    config_schema_version: str = Field(default="1.0", min_length=1)
    operation_input_schemas: dict[str, dict[str, Any]]
    result_schema_version: str = REPORT_SCHEMA_VERSION
    capabilities: Capabilities

    @model_validator(mode="after")
    def _operations_are_consistent(self) -> Manifest:
        operations = self.supported_operations
        if len(set(operations)) != len(operations):
            raise ValueError("supported_operations must not contain duplicates")
        if set(operations) != set(self.operation_input_schemas):
            raise ValueError("operation_input_schemas keys must match supported_operations exactly")
        return self


class ConfigValidateRequest(AgentModel):
    contract_version: str = CONTRACT_VERSION
    config_revision: int = Field(ge=1)
    config: dict[str, Any]


class ConfigValidateResponse(AgentModel):
    valid: bool = True

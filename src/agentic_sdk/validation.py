from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator
from pydantic import ValidationError

from .contracts.common import FieldError


def _format_path(parts: list[Any] | tuple[Any, ...]) -> str:
    result = ""
    for part in parts:
        if isinstance(part, int):
            result += f"[{part}]"
        else:
            result = f"{result}.{part}" if result else str(part)
    return result or "$"


def json_schema_errors(
    instance: Any,
    schema: dict[str, Any],
    *,
    prefix: str | None = None,
) -> list[FieldError]:
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(instance), key=lambda err: list(err.absolute_path))
    field_errors: list[FieldError] = []
    for err in errors:
        path = _format_path(list(err.absolute_path))
        if prefix:
            path = prefix if path == "$" else f"{prefix}.{path}"
        field_errors.append(
            FieldError(
                field=path,
                message=err.message,
                code=err.validator or "schema_validation",
            )
        )
    return field_errors


def pydantic_errors(exc: ValidationError, *, prefix: str | None = None) -> list[FieldError]:
    field_errors: list[FieldError] = []
    for err in exc.errors():
        loc = [part for part in err.get("loc", ()) if part != "body"]
        path = _format_path(loc)
        if prefix:
            path = prefix if path == "$" else f"{prefix}.{path}"
        field_errors.append(
            FieldError(
                field=path,
                message=err.get("msg", "invalid value"),
                code=err.get("type", "validation_error"),
            )
        )
    return field_errors

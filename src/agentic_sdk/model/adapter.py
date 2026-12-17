from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, TypeVar

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JsonSchemaValidationError
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

logger = logging.getLogger("agentic_sdk.model")

T = TypeVar("T")

JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class ModelError(Exception):
    """Base class for model adapter errors."""


class ModelConfigurationError(ModelError):
    """The model endpoint is missing or configured unsupported."""


class ModelCallBudgetExceeded(ModelError):
    """The execution's model-call budget is exhausted."""


class ModelRequestError(ModelError):
    def __init__(
        self,
        message: str,
        *,
        retryable: bool,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


class ModelResponseError(ModelError):
    """The model did not return JSON matching the requested schema."""


@dataclass(slots=True)
class ModelBudget:
    max_calls: int
    used: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        if self.max_calls < 0:
            raise ValueError("max_calls must be >= 0")

    @property
    def remaining(self) -> int:
        return max(0, self.max_calls - self.used)

    def consume(self) -> None:
        if self.used >= self.max_calls:
            raise ModelCallBudgetExceeded(f"model call budget exceeded (limit {self.max_calls})")
        self.used += 1


@dataclass(slots=True)
class ModelUsage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_latency_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class ModelSettings:
    base_url: str
    model: str
    api_style: str = "chat_completions"
    api_key: str | None = None
    timeout_seconds: float = 60.0
    max_retries: int = 2
    concurrency_limit: int = 4
    response_format: str = "json_object"


class StructuredModel(Protocol):
    model_id: str

    async def complete_json(
        self,
        *,
        system: str,
        user: str,
        schema: type[T] | dict[str, Any],
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> Any: ...

    async def aclose(self) -> None: ...


def _extract_content(payload: Mapping[str, Any]) -> str:
    try:
        message = payload["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelResponseError("model response has no choices[0].message") from exc
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif isinstance(part, str):
                parts.append(part)
        return "".join(parts)
    raise ModelResponseError("model response has no text content")


def _extract_responses_content(payload: Mapping[str, Any]) -> str:
    direct = payload.get("output_text")
    if isinstance(direct, str) and direct:
        return direct
    output = payload.get("output")
    if not isinstance(output, list):
        raise ModelResponseError("Responses payload has no output")
    parts: list[str] = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") == "output_text":
                value = part.get("text")
                if isinstance(value, str):
                    parts.append(value)
    if not parts:
        raise ModelResponseError("Responses payload has no output_text")
    return "".join(parts)


def parse_json_content(content: str) -> Any:
    cleaned = content.strip()
    cleaned = JSON_FENCE_RE.sub("", cleaned).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    start_positions = [pos for pos in (cleaned.find("{"), cleaned.find("[")) if pos >= 0]
    if not start_positions:
        raise ModelResponseError("model response did not contain JSON")
    start = min(start_positions)
    end = max(cleaned.rfind("}"), cleaned.rfind("]"))
    if end <= start:
        raise ModelResponseError("model response did not contain complete JSON")
    try:
        return json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ModelResponseError(f"model response was not valid JSON: {exc.msg}") from exc


def _validate_payload[T](schema: type[T] | dict[str, Any], payload: Any) -> Any:
    if isinstance(schema, type) and issubclass(schema, BaseModel):
        return schema.model_validate(payload)
    Draft202012Validator(schema).validate(payload)
    return payload


class OpenAIChatModel:
    """Small OpenAI-compatible Chat Completions / Responses adapter.

    It assumes only `POST {base_url}/chat/completions` with message content and
    validates every response against the caller's Pydantic model or JSON Schema.
    Structured output, streaming, and tool calling are not required.
    """

    def __init__(
        self,
        settings: ModelSettings,
        budget: ModelBudget,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Any = asyncio.sleep,
    ) -> None:
        if settings.api_style not in {"chat_completions", "responses"}:
            raise ModelConfigurationError(
                f"unsupported model API style {settings.api_style!r}; "
                "supported styles: chat_completions, responses"
            )
        if settings.concurrency_limit < 1:
            raise ModelConfigurationError("concurrency_limit must be >= 1")
        if settings.max_retries < 0:
            raise ModelConfigurationError("max_retries must be >= 0")
        self.settings = settings
        self.budget = budget
        self.model_id = settings.model
        self.usage = ModelUsage()
        self._sleep = sleep
        self._semaphore = asyncio.Semaphore(settings.concurrency_limit)
        headers = {"Content-Type": "application/json"}
        if settings.api_key:
            headers["Authorization"] = f"Bearer {settings.api_key}"
        self._client = httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(settings.timeout_seconds),
            transport=transport,
        )

    @property
    def _url(self) -> str:
        endpoint = "/responses" if self.settings.api_style == "responses" else "/chat/completions"
        return self.settings.base_url.rstrip("/") + endpoint

    async def aclose(self) -> None:
        await self._client.aclose()

    async def complete_json(
        self,
        *,
        system: str,
        user: str,
        schema: type[T] | dict[str, Any],
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> Any:
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        last_error: Exception | None = None

        for attempt in range(self.settings.max_retries + 1):
            if self.settings.api_style == "responses":
                body: dict[str, Any] = {"model": self.settings.model, "input": messages}
                if max_output_tokens is not None:
                    body["max_output_tokens"] = max_output_tokens
                if self.settings.response_format == "json_object":
                    body["text"] = {"format": {"type": "json_object"}}
            else:
                body = {
                    "model": self.settings.model,
                    "messages": messages,
                    "temperature": temperature,
                }
                if max_output_tokens is not None:
                    body["max_tokens"] = max_output_tokens
                if self.settings.response_format == "json_object":
                    body["response_format"] = {"type": "json_object"}
            if self.settings.response_format not in {"json_object", "none"}:
                raise ModelConfigurationError("response_format must be 'json_object' or 'none'")

            self.budget.consume()
            started = time.perf_counter()
            try:
                async with self._semaphore:
                    response = await self._client.post(self._url, json=body)
            except httpx.TimeoutException as exc:
                last_error = ModelRequestError(
                    f"model request timed out after {self.settings.timeout_seconds}s",
                    retryable=True,
                )
                self._log(attempt, time.perf_counter() - started, status=None, error=str(exc))
                if await self._backoff(attempt, None):
                    continue
                raise last_error from exc
            except httpx.HTTPError as exc:
                last_error = ModelRequestError(
                    f"model request failed: {exc.__class__.__name__}",
                    retryable=True,
                )
                self._log(attempt, time.perf_counter() - started, status=None, error=str(exc))
                if await self._backoff(attempt, None):
                    continue
                raise last_error from exc

            latency = time.perf_counter() - started
            status = response.status_code
            self.usage.calls += 1
            self.usage.total_latency_ms += latency * 1000

            if status == 429 or status >= 500:
                last_error = ModelRequestError(
                    f"model endpoint returned HTTP {status}",
                    retryable=True,
                    status_code=status,
                )
                self._log(attempt, latency, status=status, error="transient HTTP error")
                if await self._backoff(attempt, response.headers.get("Retry-After")):
                    continue
                raise last_error

            if status >= 400:
                self._log(attempt, latency, status=status, error="request rejected")
                raise ModelRequestError(
                    f"model endpoint rejected the request (HTTP {status}): {response.text[:300]}",
                    retryable=False,
                    status_code=status,
                )

            try:
                payload = response.json()
            except ValueError as exc:
                last_error = ModelResponseError("model endpoint returned non-JSON body")
                self._log(attempt, latency, status=status, error=str(last_error))
                if await self._backoff(attempt, None):
                    continue
                raise last_error from exc

            usage_payload = payload.get("usage") if isinstance(payload, dict) else None
            prompt_tokens = None
            completion_tokens = None
            if isinstance(usage_payload, dict):
                prompt_tokens = usage_payload.get(
                    "prompt_tokens", usage_payload.get("input_tokens")
                )
                completion_tokens = usage_payload.get(
                    "completion_tokens", usage_payload.get("output_tokens")
                )
                if isinstance(prompt_tokens, int):
                    self.usage.prompt_tokens += prompt_tokens
                if isinstance(completion_tokens, int):
                    self.usage.completion_tokens += completion_tokens

            try:
                content = (
                    _extract_responses_content(payload)
                    if self.settings.api_style == "responses"
                    else _extract_content(payload)
                )
                parsed = parse_json_content(content)
                validated = _validate_payload(schema, parsed)
                self._log(
                    attempt,
                    latency,
                    status=status,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                )
                return validated
            except (ModelResponseError, PydanticValidationError, JsonSchemaValidationError) as exc:
                last_error = ModelResponseError(str(exc))
                self._log(
                    attempt,
                    latency,
                    status=status,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    error=str(exc),
                )
                if attempt < self.settings.max_retries:
                    previous_content = ""
                    try:
                        previous_content = (
                            _extract_responses_content(payload)
                            if self.settings.api_style == "responses"
                            else _extract_content(payload)
                        )[:4000]
                    except ModelResponseError:
                        pass
                    messages = [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ]
                    if previous_content:
                        messages.append({"role": "assistant", "content": previous_content})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "That response was invalid: "
                                f"{str(exc)[:500]}. Reply again with ONLY JSON "
                                "matching the required schema."
                            ),
                        }
                    )
                    if await self._backoff(attempt, None):
                        continue

        raise last_error or ModelResponseError("model call failed without an error")

    async def _backoff(self, attempt: int, retry_after: str | None) -> bool:
        if attempt >= self.settings.max_retries:
            return False
        delay = min(30.0, 0.5 * (2**attempt))
        if retry_after:
            try:
                delay = max(delay, min(30.0, float(retry_after)))
            except ValueError:
                pass
        await self._sleep(delay)
        return True

    def _log(
        self,
        attempt: int,
        latency_seconds: float,
        *,
        status: int | None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        error: str | None = None,
    ) -> None:
        logger.info(
            "model call",
            extra={
                "model": self.settings.model,
                "attempt": attempt + 1,
                "status": status,
                "latency_ms": round(latency_seconds * 1000, 1),
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "error": error,
            },
        )


def _env_number(
    env: Mapping[str, str],
    name: str,
    default: float,
    *,
    cast: type[float] | type[int],
) -> Any:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return cast(raw)
    except ValueError as exc:
        raise ModelConfigurationError(f"{name} must be a number") from exc


def load_api_key_from_env(env: Mapping[str, str]) -> str | None:
    key_file = env.get("AGENTIC_MODEL_API_KEY_FILE", "").strip()
    if key_file:
        path = Path(key_file)
        try:
            return path.read_text(encoding="utf-8").strip() or None
        except OSError as exc:
            raise ModelConfigurationError(f"could not read model API key file {path}") from exc
    value = env.get("AGENTIC_MODEL_API_KEY", "").strip()
    return value or None


def settings_from_env(
    env: Mapping[str, str] | None = None,
    *,
    base_url: str | None = None,
    model: str | None = None,
) -> ModelSettings:
    source = env if env is not None else os.environ
    provider_config: dict[str, Any] = {}
    config_file = source.get("AGENTIC_MODEL_CONFIG_FILE", "").strip()
    if config_file:
        try:
            provider_config = tomllib.loads(Path(config_file).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ModelConfigurationError("could not read model provider config") from exc
    provider_name = provider_config.get("model_provider", "")
    provider = provider_config.get("model_providers", {}).get(provider_name, {})
    resolved_base_url = (
        base_url or source.get("AGENTIC_MODEL_BASE_URL") or provider.get("base_url", "")
    ).strip()
    resolved_model = (
        model or source.get("AGENTIC_MODEL_NAME") or provider_config.get("model", "")
    ).strip()
    if not resolved_base_url:
        raise ModelConfigurationError("AGENTIC_MODEL_BASE_URL is not configured")
    if not resolved_model:
        raise ModelConfigurationError("AGENTIC_MODEL_NAME is not configured")
    default_format = "none" if provider.get("wire_api") == "responses" else "json_object"
    response_format = source.get("AGENTIC_MODEL_RESPONSE_FORMAT", default_format).strip()
    if response_format not in {"json_object", "none"}:
        raise ModelConfigurationError(
            "AGENTIC_MODEL_RESPONSE_FORMAT must be 'json_object' or 'none'"
        )
    api_key = load_api_key_from_env(source) or source.get(provider.get("env_key", ""))
    if provider.get("env_key") and not api_key:
        raise ModelConfigurationError("model provider API key is not available")
    return ModelSettings(
        base_url=resolved_base_url,
        model=resolved_model,
        api_style=source.get(
            "AGENTIC_MODEL_API_STYLE", provider.get("wire_api", "chat_completions")
        ).strip()
        or "chat_completions",
        api_key=api_key,
        timeout_seconds=float(
            _env_number(source, "AGENTIC_MODEL_TIMEOUT_SECONDS", 60.0, cast=float)
        ),
        max_retries=int(_env_number(source, "AGENTIC_MODEL_MAX_RETRIES", 2, cast=int)),
        concurrency_limit=int(_env_number(source, "AGENTIC_MODEL_CONCURRENCY", 4, cast=int)),
        response_format=response_format,
    )


def create_model_client_from_env(
    budget: ModelBudget,
    *,
    environ: Mapping[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> OpenAIChatModel:
    settings = settings_from_env(environ)
    return OpenAIChatModel(settings, budget, transport=transport)

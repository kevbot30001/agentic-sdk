from __future__ import annotations

import json

import httpx
import pytest
from pydantic import BaseModel

from agentic_sdk.model import (
    ModelBudget,
    ModelCallBudgetExceeded,
    ModelConfigurationError,
    ModelRequestError,
    ModelResponseError,
    ModelSettings,
    OpenAIChatModel,
    create_model_client_from_env,
    parse_json_content,
    settings_from_env,
)


class Answer(BaseModel):
    value: int
    label: str


def make_model(handler, *, budget: int = 10, retries: int = 2, **kwargs):
    transport = httpx.MockTransport(handler)
    settings = ModelSettings(
        base_url="https://model.example/v1",
        model="school-model",
        api_key="secret-key",
        max_retries=retries,
        timeout_seconds=1,
        **kwargs,
    )
    client = OpenAIChatModel(settings, ModelBudget(budget), transport=transport)
    return client


def completion(content: str, *, prompt_tokens: int = 7, completion_tokens: int = 5):
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        },
    }


def test_complete_json_validates_and_tracks_usage():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers["Authorization"] == "Bearer secret-key"
        assert request.url == httpx.URL("https://model.example/v1/chat/completions")
        body = json.loads(request.content)
        assert body["model"] == "school-model"
        assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(200, json=completion('```json\n{"value": 3, "label": "ok"}\n```'))

    async def run():
        client = make_model(handler)
        result = await client.complete_json(
            system="Be exact.", user="Return an answer.", schema=Answer
        )
        assert result == Answer(value=3, label="ok")
        assert client.usage.calls == 1
        assert client.usage.prompt_tokens == 7
        assert client.usage.completion_tokens == 5
        assert len(requests) == 1
        await client.aclose()

    import asyncio

    asyncio.run(run())


def test_responses_api_parses_output_messages_and_usage():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == httpx.URL("https://model.example/v1/responses")
        body = json.loads(request.content)
        assert body["input"][0] == {"role": "system", "content": "Be exact."}
        assert "temperature" not in body
        assert "response_format" not in body
        return httpx.Response(
            200,
            json={
                "output": [
                    {"type": "reasoning", "summary": []},
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": '{"value": 4, "label": "ok"}'}],
                    },
                ],
                "usage": {"input_tokens": 9, "output_tokens": 6},
            },
        )

    async def run():
        client = make_model(handler, api_style="responses", response_format="none")
        result = await client.complete_json(system="Be exact.", user="Answer.", schema=Answer)
        assert result == Answer(value=4, label="ok")
        assert client.usage.prompt_tokens == 9
        assert client.usage.completion_tokens == 6
        await client.aclose()

    import asyncio

    asyncio.run(run())


def test_retryable_http_errors_retry_then_succeed():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, text="slow down")
        if calls["n"] == 2:
            return httpx.Response(503, text="down")
        return httpx.Response(200, json=completion('{"value": 1, "label": "finally"}'))

    async def run():
        client = make_model(handler, budget=5, retries=2)
        client._sleep = lambda delay: _immediate()
        result = await client.complete_json(system="s", user="u", schema=Answer)
        assert result.label == "finally"
        assert calls["n"] == 3
        await client.aclose()

    import asyncio

    asyncio.run(run())


async def _immediate():
    return None


def test_invalid_json_is_repaired_once_then_validated():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, json=completion("not json at all"))
        body = json.loads(request.content)
        assert body["messages"][-1]["role"] == "user"
        assert "invalid" in body["messages"][-1]["content"].lower()
        return httpx.Response(200, json=completion('{"value": 2, "label": "fixed"}'))

    async def run():
        client = make_model(handler, budget=5, retries=1)
        client._sleep = lambda delay: _immediate()
        result = await client.complete_json(system="s", user="u", schema=Answer)
        assert result == Answer(value=2, label="fixed")
        assert calls["n"] == 2
        await client.aclose()

    import asyncio

    asyncio.run(run())


def test_model_call_budget_is_enforced():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=completion('{"value": 1, "label": "ok"}'))

    async def run():
        client = make_model(handler, budget=1, retries=0)
        await client.complete_json(system="s", user="u", schema=Answer)
        with pytest.raises(ModelCallBudgetExceeded):
            await client.complete_json(system="s", user="u", schema=Answer)
        await client.aclose()

    import asyncio

    asyncio.run(run())


def test_non_retryable_http_error_is_not_retried():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(400, text="bad request")

    async def run():
        client = make_model(handler, budget=5, retries=2)
        with pytest.raises(ModelRequestError) as exc_info:
            await client.complete_json(system="s", user="u", schema=Answer)
        assert exc_info.value.retryable is False
        assert calls["n"] == 1
        await client.aclose()

    import asyncio

    asyncio.run(run())


def test_invalid_schema_after_retries_raises_response_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=completion('{"value": "not an int", "label": "x"}'))

    async def run():
        client = make_model(handler, budget=5, retries=1)
        client._sleep = lambda delay: _immediate()
        with pytest.raises(ModelResponseError):
            await client.complete_json(system="s", user="u", schema=Answer)
        await client.aclose()

    import asyncio

    asyncio.run(run())


def test_settings_from_env_reads_secret_file(tmp_path):
    key_file = tmp_path / "model_key"
    key_file.write_text("from-file\n", encoding="utf-8")
    settings = settings_from_env(
        {
            "AGENTIC_MODEL_BASE_URL": "https://model.example/v1",
            "AGENTIC_MODEL_NAME": "school-model",
            "AGENTIC_MODEL_API_KEY_FILE": str(key_file),
            "AGENTIC_MODEL_MAX_RETRIES": "1",
        }
    )
    assert settings.api_key == "from-file"
    assert settings.max_retries == 1
    assert settings.base_url == "https://model.example/v1"


def test_settings_from_local_provider_config_uses_responses_api(tmp_path):
    config = tmp_path / "provider.toml"
    config.write_text(
        'model = "coding"\nmodel_provider = "soclaas"\n'
        '[model_providers.soclaas]\nbase_url = "https://school.example/v1"\n'
        'wire_api = "responses"\nenv_key = "SOCLAAS_API_KEY"\n'
    )
    settings = settings_from_env(
        {"AGENTIC_MODEL_CONFIG_FILE": str(config), "SOCLAAS_API_KEY": "test-secret"}
    )
    assert settings.base_url == "https://school.example/v1"
    assert settings.model == "coding"
    assert settings.api_style == "responses"
    assert settings.response_format == "none"
    assert settings.api_key == "test-secret"
    with pytest.raises(ModelConfigurationError, match="key is not available"):
        settings_from_env({"AGENTIC_MODEL_CONFIG_FILE": str(config)})


def test_missing_model_configuration_fails_clearly(tmp_path):
    with pytest.raises(ModelConfigurationError):
        settings_from_env({}, base_url="", model="")
    with pytest.raises(ModelConfigurationError):
        settings_from_env(
            {
                "AGENTIC_MODEL_BASE_URL": "https://model.example/v1",
                "AGENTIC_MODEL_NAME": "m",
                "AGENTIC_MODEL_API_KEY_FILE": str(tmp_path / "missing"),
            }
        )
    with pytest.raises(ModelConfigurationError):
        create_model_client_from_env(
            ModelBudget(1),
            environ={
                "AGENTIC_MODEL_BASE_URL": "https://model.example/v1",
                "AGENTIC_MODEL_NAME": "m",
                "AGENTIC_MODEL_API_STYLE": "unsupported",
            },
        )


def test_parse_json_content_handles_chatter_and_fences():
    assert parse_json_content('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_content('Here you go: {"a": 2} thanks') == {"a": 2}
    with pytest.raises(ModelResponseError):
        parse_json_content("no json here")

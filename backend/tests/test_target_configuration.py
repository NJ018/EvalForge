import asyncio
from functools import partial
from uuid import uuid4

import httpx2
import pytest
from pydantic import ValidationError

from backend.app.core.config import Settings
from backend.app.evaluations.http_target import (
    MAX_RESPONSE_BYTES,
    HttpTargetError,
    execute_http_target,
)
from backend.app.evaluations.schemas import DatasetCase, HttpTargetConfig
from backend.app.gateway.base import GatewayError
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.gateway.routing import available_models, model_gateway


def test_model_registry_scopes_credentials_and_checks_judge_capability() -> None:
    org, other = uuid4(), uuid4()
    settings = Settings(
        app_env="test",
        database_url="postgresql+asyncpg://fixture@127.0.0.1/fixture",
        redis_url="redis://127.0.0.1:6379/0",
        live_model_keys={org: {"openai/legacy": "legacy-key", "openai/disabled": "disabled-key"}},
        model_registry={
            org: {
                "openai/configured": {
                    "display_name": "Text model",
                    "supports_structured_output": False,
                    "secret_ref": {"name": "configured-secret"},
                },
                "openai/disabled": {"enabled": False},
                "openai/other-secret": {"secret_ref": {"name": "other-secret"}},
            }
        },
        model_secrets={
            org: {"configured-secret": "synthetic-key"},
            other: {"other-secret": "other-key"},
        },
    )
    models = available_models(settings, org)
    assert [model.id for model in models] == [MOCK_MODEL, "openai/configured", "openai/legacy"]
    assert models[1].display_name == "Text model"
    assert "secret" not in models[1].model_dump_json()
    assert [model.id for model in available_models(settings, other)] == [MOCK_MODEL]
    with pytest.raises(GatewayError) as unsupported:
        model_gateway(settings, org, "openai/configured", structured_output=True)
    assert unsupported.value.code == "model_capability_unavailable"
    with pytest.raises(GatewayError) as disabled:
        model_gateway(settings, org, "openai/disabled")
    assert disabled.value.code == "model_unavailable"


@pytest.mark.parametrize(
    "url", ["http://example.test/evaluate", "https://example.test/evaluate?token=test"]
)
def test_http_endpoint_configuration_requires_approved_url_shape(url: str) -> None:
    with pytest.raises(ValidationError):
        Settings(
            app_env="test",
            database_url="postgresql+asyncpg://fixture@127.0.0.1/fixture",
            redis_url="redis://127.0.0.1:6379/0",
            http_target_endpoints={uuid4(): {"example": {"url": url}}},
        )


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b'{"response": 42}', "invalid_http_response"),
        (b"x" * (MAX_RESPONSE_BYTES + 1), "http_response_too_large"),
    ],
)
def test_http_target_bounds_success_responses(monkeypatch, body: bytes, code: str) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, stream=httpx2.ByteStream(body))

    client = partial(httpx2.AsyncClient, transport=httpx2.MockTransport(handler))
    monkeypatch.setattr(httpx2, "AsyncClient", client)
    settings, org, target, case = configured_http_target()
    with pytest.raises(HttpTargetError) as error:
        asyncio.run(execute_http_target(settings, org, target, uuid4(), case))
    assert error.value.code == code
    assert error.value.status_code == 200


def test_http_target_enforces_total_timeout(monkeypatch) -> None:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        await asyncio.Event().wait()
        raise AssertionError("The request should time out")

    client = partial(httpx2.AsyncClient, transport=httpx2.MockTransport(handler))
    monkeypatch.setattr(httpx2, "AsyncClient", client)
    settings, org, target, case = configured_http_target()
    with pytest.raises(GatewayError) as error:
        asyncio.run(execute_http_target(settings, org, target, uuid4(), case))
    assert error.value.code == "http_target_timeout"


def configured_http_target():
    org = uuid4()
    url = "https://example.test/evaluate"
    settings = Settings(
        app_env="test",
        database_url="postgresql+asyncpg://fixture@127.0.0.1/fixture",
        redis_url="redis://127.0.0.1:6379/0",
        http_target_endpoints={org: {"example": {"url": url}}},
    )
    target = HttpTargetConfig(endpoint_id="example", url=url, timeout_seconds=1)
    case = DatasetCase.model_validate(
        {
            "id": "example",
            "title": "Example",
            "input": {"messages": [{"role": "user", "content": "Example"}]},
            "expected": {"reference_answer": "Example"},
        }
    )
    return settings, org, target, case

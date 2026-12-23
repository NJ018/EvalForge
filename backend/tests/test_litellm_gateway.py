import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel, SecretStr

from backend.app.gateway.base import GatewayError, Message, ModelRequest
from backend.app.gateway.litellm import PROVIDER_ENDPOINTS, LiteLLMGateway


def test_gateway_routes_to_one_model_and_preserves_reported_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    async def completion(**kwargs: Any) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            model="reported-snapshot",
            choices=[SimpleNamespace(message=SimpleNamespace(content="answer"))],
            usage=SimpleNamespace(prompt_tokens=12, completion_tokens=3),
        )

    monkeypatch.setattr(
        "backend.app.gateway.litellm.import_module",
        lambda _: SimpleNamespace(acompletion=completion, Timeout=TimeoutError),
    )
    request = ModelRequest(
        model_id="openai/requested", messages=[Message(role="user", content="Hi")]
    )
    result = asyncio.run(LiteLLMGateway(SecretStr("fixture-key")).generate(request))

    assert result.model_id == "reported-snapshot"
    assert result.text == "answer"
    assert (result.input_tokens, result.output_tokens) == (12, 3)
    assert len(calls) == 1
    assert calls[0]["model"] == request.model_id
    assert calls[0]["api_base"] == PROVIDER_ENDPOINTS["openai"]
    assert calls[0]["fallbacks"] == []
    assert calls[0]["num_retries"] == calls[0]["max_retries"] == 0
    assert calls[0]["caching"] is False
    assert calls[0]["no-log"] is True


def test_draft_schema_requires_properties_and_keeps_nullable_fields(monkeypatch) -> None:
    class Result(BaseModel):
        summary: str = "sample"
        note: str | None = None

    async def completion(**kwargs: Any) -> SimpleNamespace:
        schema = kwargs["response_format"]["json_schema"]["schema"]
        assert schema["required"] == ["summary", "note"]
        assert schema["additionalProperties"] is False
        assert schema["properties"]["summary"] == {"type": "string"}
        assert schema["properties"]["note"]["anyOf"][-1] == {"type": "null"}
        return SimpleNamespace(
            model="fixture",
            choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))],
        )

    monkeypatch.setattr(
        "backend.app.gateway.litellm.import_module",
        lambda _: SimpleNamespace(acompletion=completion, Timeout=TimeoutError),
    )
    request = ModelRequest(
        model_id="openai/example",
        messages=[Message(role="user", content="Draft")],
        response_format=Result,
    )
    asyncio.run(LiteLLMGateway(SecretStr("fixture-key")).generate(request))


def test_gateway_sanitizes_provider_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    async def completion(**_: Any) -> None:
        raise ValueError("example provider exception containing sensitive request data")

    monkeypatch.setattr(
        "backend.app.gateway.litellm.import_module",
        lambda _: SimpleNamespace(acompletion=completion, Timeout=TimeoutError),
    )
    request = ModelRequest(
        model_id="openai/requested", messages=[Message(role="user", content="Hi")]
    )
    with pytest.raises(GatewayError) as exc:
        asyncio.run(LiteLLMGateway(SecretStr("fixture-key")).generate(request))
    assert exc.value.code == "provider_error"
    assert "sensitive request data" not in str(exc.value)


@pytest.mark.parametrize(
    ("identifier", "expected"),
    [("chatcmpl-fixture", "chatcmpl-fixture"), ("", None), ("x" * 201, None), (42, None)],
)
def test_gateway_keeps_a_valid_provider_request_identifier(
    monkeypatch: pytest.MonkeyPatch, identifier: object, expected: str | None
) -> None:
    async def completion(**_: Any) -> SimpleNamespace:
        return SimpleNamespace(
            id=identifier,
            model="reported-snapshot",
            choices=[SimpleNamespace(message=SimpleNamespace(content="answer"))],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        )

    monkeypatch.setattr(
        "backend.app.gateway.litellm.import_module",
        lambda _: SimpleNamespace(acompletion=completion, Timeout=TimeoutError),
    )
    request = ModelRequest(
        model_id="openai/requested", messages=[Message(role="user", content="Hi")]
    )
    result = asyncio.run(LiteLLMGateway(SecretStr("fixture-key")).generate(request))
    assert result.request_id == expected


def test_unconfigured_provider_errors_report_that_nothing_was_sent() -> None:
    request = ModelRequest(model_id="unknown/model", messages=[Message(role="user", content="Hi")])
    with pytest.raises(GatewayError) as exc:
        asyncio.run(LiteLLMGateway(SecretStr("fixture-key")).generate(request))
    assert exc.value.sent is False

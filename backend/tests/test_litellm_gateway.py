import asyncio
import os
import time
from time import perf_counter
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel, SecretStr

from backend.app.core.logging import JsonFormatter
from backend.app.evaluations.metrics import call_metrics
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


def fake_sdk(completion: Any, seen: dict[str, Any] | None = None) -> Any:
    def load(name: str) -> SimpleNamespace:
        if seen is not None:
            seen["offline"] = os.environ.get("LITELLM_OFFLINE_MODE")
            seen["mode"] = os.environ.get("LITELLM_MODE")
        return SimpleNamespace(
            acompletion=completion, Timeout=TimeoutError, drop_params=True, modify_params=True
        )

    return load


def test_sdk_uses_its_bundled_catalogs_and_cannot_drop_or_rewrite_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LITELLM_OFFLINE_MODE", raising=False)
    monkeypatch.delenv("LITELLM_MODE", raising=False)
    seen: dict[str, Any] = {}
    calls: list[dict[str, Any]] = []
    sdks: list[Any] = []

    async def completion(**kwargs: Any) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            model="m", choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))]
        )

    load = fake_sdk(completion, seen)

    def import_module(name: str) -> Any:
        sdks.append(load(name))
        return sdks[-1]

    monkeypatch.setattr("backend.app.gateway.litellm.import_module", import_module)
    request = ModelRequest(model_id="openai/m", messages=[Message(role="user", content="Hi")])
    asyncio.run(LiteLLMGateway(SecretStr("fixture-key")).generate(request))

    # Offline mode must be in place before the import, which is when LiteLLM would fetch.
    assert seen["offline"] == "true"
    assert seen["mode"] == "PRODUCTION"
    assert sdks[0].drop_params is False
    assert sdks[0].modify_params is False
    assert sdks[0].suppress_debug_info is True
    assert calls[0]["drop_params"] is False


@pytest.mark.parametrize(
    ("model_id", "hidden", "identifier", "expected"),
    [
        # LiteLLM replaces Anthropic's message ID with a generated chatcmpl- ID.
        ("anthropic/m", {}, "chatcmpl-generated", None),
        (
            "anthropic/m",
            {"additional_headers": {"llm_provider-request-id": "req_anthropic"}},
            "chatcmpl-generated",
            "req_anthropic",
        ),
        (
            "openai/m",
            {"additional_headers": {"llm_provider-x-request-id": "req_openai"}},
            "chatcmpl-1",
            "req_openai",
        ),
        (
            "openai/m",
            {"additional_headers": {"llm_provider-x-request-id": ""}},
            "chatcmpl-1",
            "chatcmpl-1",
        ),
    ],
)
def test_gateway_records_only_identifiers_the_provider_issued(
    monkeypatch: pytest.MonkeyPatch,
    model_id: str,
    hidden: dict[str, Any],
    identifier: str,
    expected: str | None,
) -> None:
    async def completion(**_: Any) -> SimpleNamespace:
        response = SimpleNamespace(
            id=identifier,
            model="reported",
            choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
        )
        response._hidden_params = hidden
        return response

    monkeypatch.setattr("backend.app.gateway.litellm.import_module", fake_sdk(completion))
    request = ModelRequest(model_id=model_id, messages=[Message(role="user", content="Hi")])
    result = asyncio.run(LiteLLMGateway(SecretStr("fixture-key")).generate(request))
    assert result.request_id == expected


def test_gateway_reports_why_generation_stopped_and_its_own_latency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def completion(**_: Any) -> SimpleNamespace:
        await asyncio.sleep(0.02)
        return SimpleNamespace(
            model="reported",
            choices=[
                SimpleNamespace(message=SimpleNamespace(content=None), finish_reason="length")
            ],
            usage=SimpleNamespace(prompt_tokens=4, completion_tokens=16),
        )

    monkeypatch.setattr("backend.app.gateway.litellm.import_module", fake_sdk(completion))
    request = ModelRequest(model_id="openai/m", messages=[Message(role="user", content="Hi")])
    result = asyncio.run(LiteLLMGateway(SecretStr("fixture-key")).generate(request))
    assert (result.text, result.finish_reason) == (None, "length")
    assert result.latency_ms is not None and result.latency_ms >= 20

    # A call that started long before the provider responded still reports the round trip.
    metrics = call_metrics(perf_counter() - 30, result, "openai/m", {})
    assert metrics.latency_ms == result.latency_ms
    fallback = call_metrics(perf_counter() - 30, None, "openai/m", {}).latency_ms
    assert fallback is not None and fallback >= 30_000


class ProviderFailure(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__("Incorrect API key provided: sk-fixture. Prompt: confidential text")
        self.status_code = status_code


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "provider_error"), (404, "provider_error"), (429, "provider_transient")],
)
def test_provider_errors_keep_status_and_type_but_never_provider_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, status: int, code: str
) -> None:
    async def completion(**_: Any) -> None:
        raise ProviderFailure(status)

    monkeypatch.setattr("backend.app.gateway.litellm.import_module", fake_sdk(completion))
    request = ModelRequest(model_id="openai/m", messages=[Message(role="user", content="Hi")])
    with caplog.at_level("WARNING", logger="evalforge.gateway"):
        with pytest.raises(GatewayError) as exc:
            asyncio.run(LiteLLMGateway(SecretStr("sk-fixture")).generate(request))
    assert (exc.value.code, exc.value.status_code, exc.value.error_type) == (
        code,
        status,
        "ProviderFailure",
    )
    assert exc.value.sent is True
    [record] = [item for item in caplog.records if item.getMessage() == "provider_call.failed"]
    names = ("model_id", "error_code", "status_code", "error_type")
    assert tuple(vars(record)[name] for name in names) == (
        "openai/m",
        code,
        status,
        "ProviderFailure",
    )
    logged = JsonFormatter().format(record)
    assert "sk-fixture" not in logged and "confidential" not in logged
    assert "sk-fixture" not in str(exc.value) and "confidential" not in str(exc.value)


def test_a_timeout_keeps_its_type(monkeypatch: pytest.MonkeyPatch) -> None:
    async def completion(**_: Any) -> None:
        await asyncio.sleep(5)

    monkeypatch.setattr("backend.app.gateway.litellm.import_module", fake_sdk(completion))
    request = ModelRequest(
        model_id="openai/m", messages=[Message(role="user", content="Hi")], timeout_seconds=1
    )
    with pytest.raises(GatewayError) as exc:
        asyncio.run(LiteLLMGateway(SecretStr("fixture-key")).generate(request))
    assert (exc.value.code, exc.value.status_code, exc.value.error_type) == (
        "model_timeout",
        None,
        "TimeoutError",
    )


def test_the_sdk_import_does_not_block_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    async def completion(**_: Any) -> SimpleNamespace:
        return SimpleNamespace(
            model="m", choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))]
        )

    load = fake_sdk(completion)

    def slow_import(name: str) -> Any:
        time.sleep(0.3)
        return load(name)

    monkeypatch.setattr("backend.app.gateway.litellm.import_module", slow_import)
    request = ModelRequest(model_id="openai/m", messages=[Message(role="user", content="Hi")])

    async def scenario() -> int:
        ticks = 0

        async def tick() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        ticker = asyncio.create_task(tick())
        await LiteLLMGateway(SecretStr("fixture-key")).generate(request)
        ticker.cancel()
        return ticks

    assert asyncio.run(scenario()) >= 10

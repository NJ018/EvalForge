import logging
import os
from asyncio import timeout, to_thread
from importlib import import_module
from time import perf_counter
from typing import Any

from pydantic import BaseModel, SecretStr

from backend.app.gateway.base import GatewayError, ModelRequest, ModelResponse

logger = logging.getLogger("evalforge.gateway")

PROVIDER_ENDPOINTS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
}
# LiteLLM keeps each provider's response headers under these names. It replaces Anthropic's
# message ID with one it generates, so the request-id header is Anthropic's only identifier.
REQUEST_ID_HEADERS = {
    "openai": "llm_provider-x-request-id",
    "anthropic": "llm_provider-request-id",
}
TRANSIENT_STATUSES = {408, 429, 500, 502, 503, 504}


async def load_sdk() -> Any:
    """Import LiteLLM without blocking the event loop and pin the behavior EvalForge relies on."""
    # Without offline mode LiteLLM fetches its model catalog and Anthropic beta-header map from
    # GitHub. The catalog decides request shaping, such as native structured output, so results
    # could change without a code change. Offline mode uses the copies in the locked release.
    os.environ["LITELLM_OFFLINE_MODE"] = "true"
    # In its default DEV mode the import loads the first .env file found above LiteLLM's install
    # directory into os.environ, which can add credentials and settings that EvalForge's own
    # configuration left out. The mode has no other effect outside LiteLLM's proxy server.
    os.environ["LITELLM_MODE"] = "PRODUCTION"
    # The first import takes seconds.
    sdk: Any = await to_thread(import_module, "litellm")
    # These process-wide switches, also set by LITELLM_DROP_PARAMS and LITELLM_MODIFY_PARAMS,
    # would drop unsupported parameters or rewrite messages despite the per-call settings.
    sdk.drop_params = False
    sdk.modify_params = False
    # Keeps LiteLLM's plain-text help banner out of the JSON log stream.
    sdk.suppress_debug_info = True
    return sdk


def reported_tokens(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def provider_text(value: object, limit: int) -> str | None:
    if not isinstance(value, str) or not 0 < len(value) <= limit or "\0" in value:
        return None
    return value


def provider_request_id(provider: str, response: object) -> str | None:
    hidden = getattr(response, "_hidden_params", None)
    headers = hidden.get("additional_headers") if isinstance(hidden, dict) else None
    candidates = [headers.get(REQUEST_ID_HEADERS[provider]) if isinstance(headers, dict) else None]
    if provider == "openai":
        # OpenAI issues the completion ID itself.
        candidates.append(getattr(response, "id", None))
    for value in candidates:
        if (identifier := provider_text(value, 200)) is not None:
            return identifier
    return None


def provider_status(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    return status if type(status) is int and 100 <= status <= 599 else None


def portable_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Use the provider's common schema subset and validate constraints locally."""
    result: dict[str, Any] = {
        key: schema[key] for key in ("type", "$ref", "enum", "description") if key in schema
    }
    if "const" in schema:
        result["enum"] = [schema["const"]]
    if "properties" in schema:
        fields = schema["properties"]
        result["properties"] = {name: portable_schema(value) for name, value in fields.items()}
        result["required"] = list(fields)
        result["additionalProperties"] = False
    if "$defs" in schema:
        result["$defs"] = {name: portable_schema(value) for name, value in schema["$defs"].items()}
    if "anyOf" in schema:
        result["anyOf"] = [portable_schema(value) for value in schema["anyOf"]]
    if "items" in schema:
        result["items"] = portable_schema(schema["items"])
    return result


def structured_format(model: type[BaseModel]) -> dict[str, Any]:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": model.__name__,
            "schema": portable_schema(model.model_json_schema()),
            "strict": True,
        },
    }


def provider_failure(
    request: ModelRequest, code: str, message: str, exc: BaseException
) -> GatewayError:
    status = provider_status(exc)
    logger.warning(
        "provider_call.failed",
        extra={
            "model_id": request.model_id,
            "error_code": code,
            "status_code": status,
            "error_type": type(exc).__name__,
        },
    )
    return GatewayError(code, message, status_code=status, error_type=type(exc).__name__)


class LiteLLMGateway:
    def __init__(self, api_key: SecretStr) -> None:
        self.api_key = api_key

    async def generate(self, request: ModelRequest) -> ModelResponse:
        provider = request.model_id.partition("/")[0]
        if provider not in PROVIDER_ENDPOINTS:
            raise GatewayError(
                "model_unavailable", "The requested model provider is unavailable.", sent=False
            )
        try:
            sdk = await load_sdk()
        except ImportError:
            raise GatewayError(
                "sdk_unavailable", "The LiteLLM SDK could not be loaded.", sent=False
            ) from None

        parameters: dict[str, Any] = {"no-log": True}
        if request.response_format is not None:
            parameters["response_format"] = structured_format(request.response_format)
        started = perf_counter()
        try:
            async with timeout(request.timeout_seconds):
                response = await sdk.acompletion(
                    model=request.model_id,
                    messages=[message.model_dump() for message in request.messages],
                    api_key=self.api_key.get_secret_value(),
                    api_base=PROVIDER_ENDPOINTS[provider],
                    timeout=request.timeout_seconds,
                    max_completion_tokens=request.max_output_tokens,
                    fallbacks=[],
                    num_retries=0,
                    max_retries=0,
                    caching=False,
                    drop_params=False,
                    **parameters,
                )
        except (TimeoutError, sdk.Timeout) as exc:
            raise provider_failure(
                request, "model_timeout", "The model request timed out.", exc
            ) from None
        except Exception as exc:
            if provider_status(exc) in TRANSIENT_STATUSES:
                raise provider_failure(
                    request, "provider_transient", "The provider is temporarily unavailable.", exc
                ) from None
            raise provider_failure(
                request, "provider_error", "The provider could not complete the request.", exc
            ) from None
        latency_ms = round((perf_counter() - started) * 1000)

        choice = response.choices[0] if response.choices else None
        text = choice.message.content if choice is not None else None
        model_id = response.model
        if not isinstance(model_id, str) or not model_id.strip():
            model_id = None
        if text is not None and not isinstance(text, str):
            raise GatewayError(
                "invalid_model_response", "The model returned an unsupported response."
            )
        for value in (text, model_id):
            if value is not None:
                try:
                    value.encode("utf-8")
                    if "\0" in value:
                        raise ValueError
                except ValueError:
                    raise GatewayError(
                        "invalid_model_response", "The model returned invalid text."
                    ) from None
        usage = getattr(response, "usage", None)
        return ModelResponse(
            model_id=model_id,
            text=text,
            input_tokens=reported_tokens(getattr(usage, "prompt_tokens", None)),
            output_tokens=reported_tokens(getattr(usage, "completion_tokens", None)),
            request_id=provider_request_id(provider, response),
            finish_reason=provider_text(getattr(choice, "finish_reason", None), 40),
            latency_ms=latency_ms,
        )

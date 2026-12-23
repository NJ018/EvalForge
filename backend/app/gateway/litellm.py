from asyncio import timeout
from importlib import import_module
from typing import Any

from pydantic import BaseModel, SecretStr

from backend.app.gateway.base import GatewayError, ModelRequest, ModelResponse

PROVIDER_ENDPOINTS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
}


def reported_tokens(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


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
            sdk = import_module("litellm")
        except ImportError:
            raise GatewayError(
                "sdk_unavailable", "The LiteLLM SDK could not be loaded.", sent=False
            ) from None

        parameters: dict[str, Any] = {"no-log": True}
        if request.response_format is not None:
            parameters["response_format"] = structured_format(request.response_format)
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
        except TimeoutError, sdk.Timeout:
            raise GatewayError("model_timeout", "The model request timed out.") from None
        except Exception as exc:
            if getattr(exc, "status_code", None) in {408, 429, 500, 502, 503, 504}:
                raise GatewayError(
                    "provider_transient", "The provider is temporarily unavailable."
                ) from None
            raise GatewayError(
                "provider_error", "The provider could not complete the request."
            ) from None

        text = response.choices[0].message.content if response.choices else None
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
        request_id = getattr(response, "id", None)
        return ModelResponse(
            model_id=model_id,
            text=text,
            input_tokens=reported_tokens(getattr(usage, "prompt_tokens", None)),
            output_tokens=reported_tokens(getattr(usage, "completion_tokens", None)),
            request_id=request_id
            if isinstance(request_id, str) and 0 < len(request_id) <= 200 and "\0" not in request_id
            else None,
        )

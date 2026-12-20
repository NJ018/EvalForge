from asyncio import timeout
from importlib import import_module
from typing import Any

from pydantic import SecretStr

from backend.app.gateway.base import GatewayError, ModelRequest, ModelResponse

PROVIDER_ENDPOINTS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
}


class LiteLLMGateway:
    def __init__(self, api_key: SecretStr) -> None:
        self.api_key = api_key

    async def generate(self, request: ModelRequest) -> ModelResponse:
        provider = request.model_id.partition("/")[0]
        if provider not in PROVIDER_ENDPOINTS:
            raise GatewayError("model_unavailable", "The requested model provider is unavailable.")
        try:
            sdk = import_module("litellm")
        except ImportError:
            raise GatewayError("sdk_unavailable", "The LiteLLM SDK could not be loaded.") from None

        parameters: dict[str, Any] = {"no-log": True}
        if request.response_format is not None:
            parameters["response_format"] = request.response_format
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
        except Exception:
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
        return ModelResponse(model_id=model_id, text=text)

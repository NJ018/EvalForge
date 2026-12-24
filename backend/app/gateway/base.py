from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.core.config import SecretReference


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=64_000)

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        if "\0" in value:
            raise ValueError("Message content cannot contain a null character")
        value.encode("utf-8")
        return value


class ModelRequest(BaseModel):
    model_id: str
    messages: list[Message]
    secret_ref: SecretReference | None = None
    response_format: type[BaseModel] | None = None
    timeout_seconds: int = 30
    max_output_tokens: int = 1024


class ModelResponse(BaseModel):
    model_id: str | None
    text: str | None
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    # The provider's identifier for the completed request, when it returns one.
    request_id: str | None = Field(default=None, max_length=200)
    # Why generation stopped, such as "stop" or "length" at the output limit. None when the
    # provider does not say.
    finish_reason: str | None = Field(default=None, max_length=40)
    # The provider round trip measured by the gateway, excluding queueing and ledger work.
    latency_ms: int | None = Field(default=None, ge=0)


class GatewayError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        sent: bool = True,
        status_code: int | None = None,
        error_type: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        # False only when the request certainly never left this process, so it cannot be billed.
        self.sent = sent
        # The provider's HTTP status and the client exception class, for diagnosis. The
        # provider's message is never kept because it can echo request data.
        self.status_code = status_code
        self.error_type = error_type


class ModelGateway(Protocol):
    async def generate(self, request: ModelRequest) -> ModelResponse: ...

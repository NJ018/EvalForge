from typing import Literal, Protocol

from pydantic import BaseModel

from backend.app.core.config import SecretReference


class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ModelRequest(BaseModel):
    model_id: str
    messages: list[Message]
    secret_ref: SecretReference | None = None


class ModelResponse(BaseModel):
    model_id: str
    text: str


class ModelGateway(Protocol):
    async def generate(self, request: ModelRequest) -> ModelResponse: ...

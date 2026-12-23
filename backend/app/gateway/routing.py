from uuid import UUID

from pydantic import SecretStr

from backend.app.core.config import ModelCapabilities, RegisteredModel, Settings
from backend.app.gateway.base import GatewayError, ModelGateway
from backend.app.gateway.litellm import LiteLLMGateway
from backend.app.gateway.mock import MOCK_MODEL, MockModelGateway


class AvailableModel(ModelCapabilities):
    id: str


def configured_model(
    settings: Settings, organization_id: UUID, model_id: str
) -> tuple[RegisteredModel, SecretStr | None]:
    entry = settings.model_registry.get(organization_id, {}).get(model_id) or RegisteredModel()
    if entry.secret_ref is not None:
        key = settings.model_secrets.get(organization_id, {}).get(entry.secret_ref.name)
    else:
        key = settings.live_model_keys.get(organization_id, {}).get(model_id)
    return entry, key if entry.enabled else None


def available_models(settings: Settings, organization_id: UUID) -> list[AvailableModel]:
    models = [AvailableModel(id=MOCK_MODEL)]
    model_ids = (
        settings.model_registry.get(organization_id, {}).keys()
        | settings.live_model_keys.get(organization_id, {}).keys()
    )
    for model_id in sorted(model_ids):
        entry, key = configured_model(settings, organization_id, model_id)
        if key is not None:
            metadata = entry.model_dump(exclude={"enabled", "secret_ref"})
            models.append(AvailableModel(id=model_id, **metadata))
    return models


def model_gateway(
    settings: Settings, organization_id: UUID, model_id: str, *, structured_output: bool = False
) -> ModelGateway:
    if model_id == MOCK_MODEL:
        return MockModelGateway()
    entry, key = configured_model(settings, organization_id, model_id)
    if key is None:
        raise GatewayError(
            "model_unavailable", "The requested model is no longer configured.", sent=False
        )
    if structured_output and not entry.supports_structured_output:
        raise GatewayError(
            "model_capability_unavailable",
            "The model cannot return structured grades.",
            sent=False,
        )
    return LiteLLMGateway(key)

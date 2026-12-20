from uuid import UUID

from backend.app.core.config import Settings
from backend.app.gateway.base import GatewayError, ModelGateway
from backend.app.gateway.litellm import LiteLLMGateway
from backend.app.gateway.mock import MOCK_MODEL, MockModelGateway


def available_models(settings: Settings, organization_id: UUID) -> list[str]:
    return [MOCK_MODEL, *sorted(settings.live_model_keys.get(organization_id, {}))]


def model_gateway(settings: Settings, organization_id: UUID, model_id: str) -> ModelGateway:
    if model_id == MOCK_MODEL:
        return MockModelGateway()
    key = settings.live_model_keys.get(organization_id, {}).get(model_id)
    if key is None:
        raise GatewayError("model_unavailable", "The requested model is no longer configured.")
    return LiteLLMGateway(key)

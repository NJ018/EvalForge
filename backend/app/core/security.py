from dataclasses import dataclass
from hmac import compare_digest
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from backend.app.core.config import Settings
from backend.app.core.errors import ApiError

bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    organization_id: UUID


async def require_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Principal:
    settings: Settings = request.app.state.settings
    if credentials is not None and settings.app_env in {"development", "test"}:
        presented = credentials.credentials.encode()
        for organization_id, token in settings.dev_organization_tokens.items():
            if compare_digest(presented, token.get_secret_value().encode()):
                return Principal(organization_id)
    raise ApiError(
        401,
        "authentication_required",
        "A valid bearer token is required.",
        headers={"WWW-Authenticate": "Bearer"},
    )

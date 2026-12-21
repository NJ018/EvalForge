from dataclasses import dataclass
from datetime import UTC, datetime
from hmac import compare_digest
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from backend.app.core.config import Settings
from backend.app.core.errors import ApiError

bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    organization_id: UUID
    credential_id: str = "development"
    role: Literal["viewer", "operator", "admin"] = "admin"


async def require_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Principal:
    settings: Settings = request.app.state.settings
    actor = None
    if credentials is not None:
        presented = credentials.credentials.encode()
        now = datetime.now(UTC)
        for key, credential in settings.access_credentials.items():
            if compare_digest(presented, credential.token.get_secret_value().encode()):
                if credential.expires_at > now:
                    actor = Principal(credential.organization_id, key, credential.role)
                break
        if actor is None and settings.app_env in {"development", "test"}:
            for organization_id, token in settings.dev_organization_tokens.items():
                if compare_digest(presented, token.get_secret_value().encode()):
                    actor = Principal(organization_id)
                    break
    if actor is None:
        raise ApiError(
            401,
            "authentication_required",
            "A valid bearer token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if actor.role == "viewer" and request.method not in {"GET", "HEAD"}:
        raise ApiError(403, "access_denied", "This action requires write access.")
    request.state.principal = actor
    return actor


async def require_admin(actor: Annotated[Principal, Depends(require_principal)]) -> Principal:
    if actor.role != "admin":
        raise ApiError(
            403, "access_denied", "This action requires organization administrator access."
        )
    return actor

from asyncio import timeout
from typing import Literal

from fastapi import APIRouter, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.app.core.errors import ApiError

router = APIRouter(prefix="/health", tags=["health"])
SCHEMA_REVISION = "0009_provider_calls"


@router.get("/live")
async def live() -> dict[str, Literal["live"]]:
    return {"status": "live"}


@router.get("/ready")
async def ready(request: Request) -> dict[str, Literal["ready"]]:
    engine: AsyncEngine = request.app.state.engine
    redis: Redis = request.app.state.redis
    try:
        async with timeout(3):
            async with engine.connect() as connection:
                revisions = await connection.scalars(
                    text("SELECT version_num FROM alembic_version")
                )
                if set(revisions) != {SCHEMA_REVISION}:
                    raise ApiError(
                        503, "schema_revision_mismatch", "Apply the expected database migration."
                    )
            await redis.ping()
    except (SQLAlchemyError, RedisError, OSError, TimeoutError) as exc:
        raise ApiError(503, "service_unavailable", "A required service is unavailable.") from exc
    return {"status": "ready"}

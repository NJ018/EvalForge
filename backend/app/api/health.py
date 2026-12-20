from asyncio import timeout
from typing import Literal

from fastapi import APIRouter, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.app.core.errors import ApiError
from backend.app.db.models import EvaluationRun

router = APIRouter(prefix="/health", tags=["health"])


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
                await connection.execute(select(EvaluationRun.id).limit(1))
            await redis.ping()
    except (SQLAlchemyError, RedisError, OSError, TimeoutError) as exc:
        raise ApiError(503, "service_unavailable", "A required service is unavailable.") from exc
    return {"status": "ready"}

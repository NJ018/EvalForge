import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from backend.app.api import (
    costs,
    evaluations,
    health,
    operations,
    projects,
    refinement,
    reports,
    traces,
)
from backend.app.core.config import Settings
from backend.app.core.errors import (
    ApiError,
    error_response,
    handle_http_error,
    handle_validation_error,
)
from backend.app.core.logging import configure_logging

logger = logging.getLogger("evalforge.api")


def create_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level)
        engine = create_async_engine(settings.database_url.get_secret_value(), pool_pre_ping=True)
        redis = Redis.from_url(settings.redis_url.get_secret_value())
        app.state.engine = engine
        app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
        app.state.redis = redis
        try:
            yield
        finally:
            await redis.aclose()
            await engine.dispose()

    local = settings.app_env in {"development", "test"}
    app = FastAPI(
        title="EvalForge",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if local else None,
        redoc_url=None,
        openapi_url="/openapi.json" if local else None,
        redirect_slashes=False,
    )
    app.state.settings = settings
    app.add_exception_handler(HTTPException, handle_http_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)

    @app.middleware("http")
    async def track_request(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request.state.request_id = uuid4().hex
        start = perf_counter()
        fields = {"request_id": request.state.request_id, "method": request.method}
        try:
            response = await call_next(request)
        except Exception as exc:
            logger.error("request.failed", extra={**fields, "error_type": type(exc).__name__})
            response = error_response(
                request, ApiError(500, "internal_error", "The request could not be completed.")
            )
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        logger.info(
            "request.completed",
            extra={
                **fields,
                "route": getattr(request.scope.get("route"), "path", None),
                "status_code": response.status_code,
                "duration_ms": round((perf_counter() - start) * 1000, 2),
            },
        )
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[str(settings.frontend_origin).removesuffix("/")],
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Eval-Verification-Token"],
        expose_headers=["X-Request-ID"],
    )
    app.include_router(health.router)
    app.include_router(projects.router)
    app.include_router(evaluations.router)
    app.include_router(traces.router)
    app.include_router(reports.router)
    app.include_router(refinement.router)
    app.include_router(operations.router)
    app.include_router(costs.router)
    return app


def load_app() -> FastAPI:
    return create_app(Settings())

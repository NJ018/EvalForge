import asyncio
import logging
from contextlib import suppress

from celery import Celery
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.accounting.ledger import expire_calls
from backend.app.core.config import Settings
from backend.app.core.logging import configure_logging
from backend.app.core.operations import DISPATCH_INTERVAL, HEARTBEAT_LIFETIME, SERVICE_HEARTBEAT
from backend.app.db.maintenance import maintain_retention
from backend.app.evaluations.runner import drain_next
from backend.app.gateway.mock import MockModelGateway, MockTarget
from backend.app.refinement.worker import drain_refinement

logger = logging.getLogger("evalforge.worker")


def run_fixture(fixture: str) -> dict[str, str | None]:
    result = asyncio.run(MockTarget(MockModelGateway()).execute(fixture))
    logger.info("worker.fixture_completed")
    return {"model_id": result.model_id, "text": result.text}


async def drain_runs(settings: Settings) -> bool:
    engine = create_async_engine(settings.database_url.get_secret_value(), pool_pre_ping=True)
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        return await drain_next(sessions, settings) or await drain_refinement(sessions, settings)
    finally:
        await engine.dispose()


async def heartbeat(settings: Settings) -> None:
    async with Redis.from_url(settings.redis_url.get_secret_value(), socket_timeout=3) as redis:
        while True:
            try:
                await redis.set(SERVICE_HEARTBEAT, "1", ex=HEARTBEAT_LIFETIME)
            except RedisError, OSError, TimeoutError:
                logger.warning("worker.heartbeat_unavailable")
            await asyncio.sleep(15)


async def dispatch_with_heartbeat(settings: Settings) -> bool:
    signal = asyncio.create_task(heartbeat(settings))
    try:
        return await drain_runs(settings)
    finally:
        signal.cancel()
        with suppress(asyncio.CancelledError):
            await signal


async def apply_retention(settings: Settings) -> int:
    engine = create_async_engine(settings.database_url.get_secret_value(), pool_pre_ping=True)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            # Close ledger rows whose owner stopped without settling, such as a stopped API call.
            if expired := await expire_calls(session):
                logger.warning("provider_call.leases_expired", extra={"count": expired})
            return await maintain_retention(session, settings.audit_retention_days)
    finally:
        await engine.dispose()


def create_worker(settings: Settings) -> Celery:
    configure_logging(settings.log_level)
    redis_url = settings.redis_url.get_secret_value()
    worker = Celery("evalforge", broker=redis_url, backend=redis_url)
    worker.conf.update(
        accept_content=["json"],
        task_serializer="json",
        result_serializer="json",
        task_default_queue="evalforge",
        result_expires=300,
        worker_enable_remote_control=False,
        worker_hijack_root_logger=False,
        worker_prefetch_multiplier=1,
        beat_scheduler="celery.beat:Scheduler",
        beat_schedule={
            "dispatch-evaluation-runs": {
                "task": "evalforge.drain_runs",
                "schedule": DISPATCH_INTERVAL,
                "options": {"expires": 10},
            },
            "apply-retention": {
                "task": "evalforge.apply_retention",
                "schedule": 60.0,
                "options": {"expires": 60},
            },
        },
    )
    worker.task(name="evalforge.run_fixture", shared=False)(run_fixture)

    def dispatch_runs() -> bool:
        return asyncio.run(dispatch_with_heartbeat(settings))

    def retention() -> int:
        return asyncio.run(apply_retention(settings))

    worker.task(name="evalforge.drain_runs", shared=False)(dispatch_runs)
    worker.task(name="evalforge.apply_retention", shared=False)(retention)
    return worker

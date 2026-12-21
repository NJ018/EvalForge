import asyncio
import logging

from celery import Celery
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.core.config import Settings
from backend.app.core.logging import configure_logging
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
                "schedule": 2.0,
                "options": {"expires": 10},
            }
        },
    )
    worker.task(name="evalforge.run_fixture", shared=False)(run_fixture)

    def dispatch_runs() -> bool:
        return asyncio.run(drain_runs(settings))

    worker.task(name="evalforge.drain_runs", shared=False)(dispatch_runs)
    return worker

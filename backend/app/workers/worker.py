import asyncio
import logging

from celery import Celery

from backend.app.core.config import Settings
from backend.app.core.logging import configure_logging
from backend.app.gateway.mock import MockModelGateway, MockTarget

logger = logging.getLogger("evalforge.worker")


def run_fixture(fixture: str) -> dict[str, str]:
    result = asyncio.run(MockTarget(MockModelGateway()).execute(fixture))
    logger.info("worker.fixture_completed")
    return {"model_id": result.model_id, "text": result.text}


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
    )
    worker.task(name="evalforge.run_fixture")(run_fixture)
    return worker

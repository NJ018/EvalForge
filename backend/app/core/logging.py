import json
import logging
from datetime import UTC, datetime
from typing import override


class JsonFormatter(logging.Formatter):
    @override
    def format(self, record: logging.LogRecord) -> str:
        event = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "event": record.getMessage(),
        }
        for key in (
            "request_id",
            "method",
            "route",
            "status_code",
            "duration_ms",
            "error_type",
            "run_id",
            "job_id",
            # Provider-call ledger events.
            "call_id",
            "model_id",
            "basis",
            "count",
            "observed_cost_usd",
            "input_tokens",
            "output_tokens",
            "error_code",
        ):
            if key in record.__dict__:
                event[key] = record.__dict__[key]
        return json.dumps(event)


def configure_logging(level: str) -> None:
    logger = logging.getLogger("evalforge")
    logger.setLevel(level)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)

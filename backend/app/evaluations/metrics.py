from decimal import Decimal
from time import perf_counter

from backend.app.core.config import ModelPricing
from backend.app.evaluations.schemas import CallMetrics
from backend.app.gateway.base import ModelResponse
from backend.app.gateway.mock import MOCK_MODEL


def call_metrics(
    started: float,
    response: ModelResponse | None,
    model_id: str | None,
    prices: dict[str, ModelPricing],
) -> CallMetrics:
    input_tokens = response.input_tokens if response else None
    output_tokens = response.output_tokens if response else None
    cost = None
    if model_id == MOCK_MODEL:
        input_tokens = output_tokens = 0
        cost = Decimal(0)
    elif input_tokens is not None and output_tokens is not None and model_id in prices:
        price = prices[model_id]
        cost = (
            Decimal(str(price.input_usd_per_million)) * input_tokens
            + Decimal(str(price.output_usd_per_million)) * output_tokens
        ) / 1_000_000
    # Prefer the gateway's own measurement of the provider round trip. The caller's clock also
    # covers dispatch bookkeeping and, on a worker's first live call, the SDK import.
    latency = response.latency_ms if response is not None else None
    return CallMetrics(
        latency_ms=latency if latency is not None else round((perf_counter() - started) * 1000),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        estimated_cost_usd=cost,
    )

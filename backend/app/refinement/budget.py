from decimal import Decimal

from backend.app.core.errors import ApiError
from backend.app.evaluations.schemas import RunManifest
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.gateway.routing import AvailableModel
from backend.app.refinement.schemas import PriceLimit


def price_limit(model: AvailableModel) -> PriceLimit:
    if model.id == MOCK_MODEL:
        return PriceLimit()
    if model.pricing is None or model.max_context_tokens is None:
        raise ApiError(
            422,
            "refinement_pricing_required",
            "Live refinement calls require registry pricing and a model context limit.",
        )
    return PriceLimit(
        pricing=model.pricing,
        max_context_tokens=model.max_context_tokens,
        max_output_tokens=model.max_output_tokens,
    )


def reserve_call(model_id: str, prices: dict[str, PriceLimit], output_tokens: int) -> Decimal:
    if model_id == MOCK_MODEL:
        return Decimal(0)
    limit = prices[model_id]
    assert limit.pricing is not None
    if limit.max_output_tokens is not None and output_tokens > limit.max_output_tokens:
        raise ApiError(
            422,
            "refinement_output_limit",
            "The requested output limit exceeds the model registry limit.",
        )
    return (
        Decimal(str(limit.pricing.input_usd_per_million)) * limit.max_context_tokens
        + Decimal(str(limit.pricing.output_usd_per_million)) * output_tokens
    ) / 1_000_000


def reserve_run(manifest: RunManifest, prices: dict[str, PriceLimit], cases: int) -> Decimal:
    assert manifest.target.model_id is not None
    policy = manifest.execution
    target = reserve_call(manifest.target.model_id, prices, policy.max_output_tokens)
    judge = (
        reserve_call(manifest.judge.model_id, prices, policy.max_output_tokens)
        if manifest.judge
        else Decimal(0)
    )
    return (target * policy.max_attempts + judge) * policy.repeats_per_case * cases


def require_budget(required: Decimal, available: Decimal) -> None:
    if required > available:
        raise ApiError(
            422,
            "refinement_budget_insufficient",
            "The estimated maximum cost of this step exceeds the remaining budget.",
        )

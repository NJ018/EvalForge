from decimal import Decimal
from uuid import uuid4

import pytest

from backend.app.core.config import ModelPricing
from backend.app.core.errors import ApiError
from backend.app.evaluations.schemas import RunManifest
from backend.app.refinement.budget import reserve_run
from backend.app.refinement.schemas import PriceLimit, SpendRead
from backend.app.refinement.studies import require_reservation, run_budget

LARGE_CONTEXT_MODEL = "openai/large-context-fixture"


def remaining(value: str) -> SpendRead:
    return SpendRead(
        known_cost_usd=Decimal(0), cost_unavailable=False, remaining_usd=Decimal(value)
    )


def assert_insufficient(reservations: list[str], available: str) -> None:
    with pytest.raises(ApiError) as exc:
        require_reservation([Decimal(value) for value in reservations], remaining(available))
    assert exc.value.status_code == 422
    assert exc.value.code == "refinement_budget_insufficient"


@pytest.mark.parametrize(
    ("reservations", "available"),
    [
        (["0"], "0"),
        (["0.0001"], "0.0001"),
        # Rounding up to eight decimal places lands exactly on the remaining budget.
        (["0.000099991"], "0.0001"),
        (["0.00005", "0.00005"], "0.0001"),
        (["0.0000499991", "0.0000499991"], "0.0001"),
        (["10000"], "10000"),
    ],
)
def test_reservations_within_the_remaining_budget_are_accepted(
    reservations: list[str], available: str
) -> None:
    require_reservation([Decimal(value) for value in reservations], remaining(available))


@pytest.mark.parametrize(
    ("reservations", "available"),
    [
        (["0.00010001"], "0.0001"),
        (["0.000100001"], "0.0001"),
        (["0.000050001", "0.000050001"], "0.0001"),
        # Each raw estimate fits, but rounding both up crosses the limit.
        (["0.000049994", "0.000050004"], "0.0001"),
        (["0.00000001"], "0"),
    ],
)
def test_reservations_above_the_remaining_budget_are_rejected(
    reservations: list[str], available: str
) -> None:
    assert_insufficient(reservations, available)


@pytest.mark.parametrize("estimate", ["10000.00000001", "30000", "1e30"])
def test_estimates_above_the_run_budget_cap_return_the_budget_error(estimate: str) -> None:
    # These previously raised a pydantic ValidationError, which the API returned as HTTP 500.
    assert_insufficient([estimate], "10000")
    assert_insufficient([estimate, estimate], "10000")


def test_large_context_pricing_reports_an_insufficient_budget() -> None:
    manifest = RunManifest.model_validate(
        {
            "target": {
                "target_id": str(uuid4()),
                "revision_id": str(uuid4()),
                "name": "Large context",
                "version": 1,
                "model_id": LARGE_CONTEXT_MODEL,
            },
            "dataset": {
                "dataset_id": str(uuid4()),
                "version_id": str(uuid4()),
                "name": "Development",
                "version": 1,
                "case_count": 100,
            },
            "judge": {"model_id": LARGE_CONTEXT_MODEL, "rubric": "Check the reference."},
            "execution": {"max_attempts": 3, "repeats_per_case": 5, "max_output_tokens": 4096},
        }
    )
    prices = {
        LARGE_CONTEXT_MODEL: PriceLimit(
            pricing=ModelPricing(
                effective_at="2026-01-01T00:00:00Z",
                input_usd_per_million=15,
                output_usd_per_million=75,
            ),
            max_context_tokens=1_000_000,
        )
    }
    reservation = reserve_run(manifest, prices, 100)
    assert reservation == Decimal("30614.4")
    with pytest.raises(ApiError) as exc:
        require_reservation([reservation], remaining("10000"))
    assert exc.value.code == "refinement_budget_insufficient"


def test_run_budget_keeps_eight_decimal_places_and_rounds_up() -> None:
    assert run_budget(Decimal(0)).max_cost_usd is None
    assert run_budget(Decimal("0.000099991")).max_cost_usd == Decimal("0.00010000")
    assert run_budget(Decimal("10000")).max_cost_usd == Decimal("10000")

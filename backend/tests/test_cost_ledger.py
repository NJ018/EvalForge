"""Provider-call ledger rules that need no database: plans, settlement, totals, and reports."""

import ast
import asyncio
import json
import logging
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from backend.app.accounting import ledger
from backend.app.accounting.ledger import (
    MESSAGE_OVERHEAD_TOKENS,
    STRUCTURED_OVERHEAD_TOKENS,
    Meter,
    Outcome,
    UnmeteredCall,
    metering,
    send,
    unmetered_calls_for_tests,
)
from backend.app.accounting.schemas import (
    CostTotals,
    LegacyReconciliationCreate,
    ReconciliationCreate,
)
from backend.app.core.config import ModelPricing
from backend.app.core.logging import JsonFormatter
from backend.app.db.models import ProviderCall
from backend.app.evaluations.results import run_metrics
from backend.app.evaluations.schemas import (
    AttemptRead,
    CallMetrics,
    CaseRead,
    DatasetCase,
    Grade,
    ReleaseResult,
    RunManifest,
    RunMetrics,
    RunRead,
)
from backend.app.gateway.base import GatewayError, Message, ModelRequest, ModelResponse
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.reporting.report import markdown_report
from backend.app.reporting.schemas import CaseCounts, RunReport

MODEL = "openai/ledger-unit"


def pricing(input_price: float, output_price: float) -> ModelPricing:
    return ModelPricing(
        effective_at=datetime(2026, 1, 1, tzinfo=UTC),
        input_usd_per_million=input_price,
        output_usd_per_million=output_price,
    )


def request(content: str = "abc", **options: Any) -> ModelRequest:
    return ModelRequest(
        model_id=options.pop("model_id", MODEL),
        messages=[Message(role="user", content=content)],
        max_output_tokens=options.pop("max_output_tokens", 10),
        **options,
    )


def row(**fields: Any) -> ProviderCall:
    values = {
        "id": uuid4(),
        "status": "dispatched",
        "basis": "request_estimate",
        "pricing": ledger.pricing_snapshot(pricing(1, 2)),
        "reserved_cost_usd": Decimal(1),
        "actual_cost_usd": None,
        "input_tokens": None,
        "output_tokens": None,
        "purpose": "target",
        "revision": 0,
        **fields,
    }
    return ProviderCall(**values)


def test_plans_choose_the_strongest_available_bound() -> None:
    mock = ledger.model_plan(request(model_id=MOCK_MODEL), None)
    assert (mock.basis, mock.reserved, mock.pricing) == ("zero_price", 0, ledger.MOCK_PRICING)
    unpriced = ledger.model_plan(request(), None)
    assert (unpriced.basis, unpriced.reserved) == ("unpriced", None)
    bounded = ledger.model_plan(request(max_output_tokens=100), pricing(3, 15), 1000)
    assert (bounded.basis, bounded.max_input_tokens) == ("context_limit", 1000)
    assert bounded.reserved == Decimal("0.0045")
    estimate = ledger.model_plan(request("añb"), pricing(1_000_000, 0))
    # One token per UTF-8 byte: "añb" is four bytes.
    assert estimate.basis == "request_estimate"
    assert estimate.reserved == 4 + MESSAGE_OVERHEAD_TOKENS
    structured = ledger.request_input_bound(request(response_format=CallMetrics))
    assert structured > 3 + MESSAGE_OVERHEAD_TOKENS + STRUCTURED_OVERHEAD_TOKENS


def test_a_context_window_is_a_bound_only_for_requests_that_certainly_fit_it() -> None:
    small = request(max_output_tokens=100)
    fits = ledger.request_input_bound(small)
    assert fits == 3 + MESSAGE_OVERHEAD_TOKENS
    edge = ledger.model_plan(small, pricing(3, 15), fits)
    assert (edge.basis, edge.max_input_tokens) == ("context_limit", fits)
    # One byte too many for the registered window: if the registry understates the provider's
    # window, the request could be billed for more input than was reserved.
    over = ledger.model_plan(small, pricing(3, 15), fits - 1)
    assert (over.basis, over.max_input_tokens) == ("request_estimate", fits - 1)
    # The window is still what is reserved, so budget checks are unchanged.
    assert over.reserved == (Decimal(3) * (fits - 1) + Decimal(15) * 100) / 1_000_000
    # A structured request carries the provider's formatting allowance, so a tiny window
    # cannot be shown to hold it.
    structured = request(response_format=CallMetrics)
    assert ledger.model_plan(structured, pricing(1, 1), 1000).basis == "request_estimate"
    assert ledger.model_plan(structured, pricing(1, 1), 100_000).basis == "context_limit"
    # Without a proven bound, a call that never settles has unknown cost, not its reservation.
    lost = row(status="unsettled", basis=over.basis, reserved_cost_usd=over.reserved)
    assert ledger.row_totals(lost).unknown_calls == 1
    held = row(status="unsettled", basis=edge.basis, reserved_cost_usd=edge.reserved)
    assert ledger.row_totals(held).unsettled_usd == edge.reserved
    http = ledger.http_plan("endpoint")
    assert (http.provider, http.basis, http.reserved, http.model_id) == (
        "http",
        "unpriced",
        None,
        None,
    )


def test_charges_use_exact_decimal_arithmetic() -> None:
    snapshot = ledger.pricing_snapshot(pricing(0.1, 0.2))
    assert snapshot["input_usd_per_million"] == "0.1"
    # Binary floats give 3 * 0.1e-6 = 3.0000000000000004e-07.
    assert ledger.charge(snapshot, 3, 0) == Decimal("0.0000003")
    assert ledger.charge(snapshot, 1, 1) == Decimal("0.0000003")
    assert ledger.charge(snapshot, None, 1) is None
    assert ledger.charge(None, 1, 1) is None
    assert ledger.charge(ledger.MOCK_PRICING, None, None) == 0


@pytest.mark.parametrize(
    ("fields", "outcome", "expected"),
    [
        (
            {},
            Outcome(error_code="model_unavailable", sent=False),
            ("released", None, "model_unavailable"),
        ),
        (
            {},
            Outcome(
                response=ModelResponse(model_id=MODEL, text="x", input_tokens=3, output_tokens=2)
            ),
            ("settled", Decimal("0.000007"), None),
        ),
        (
            {},
            Outcome(response=ModelResponse(model_id=MODEL, text="x")),
            ("unsettled", None, "usage_unavailable"),
        ),
        ({}, Outcome(error_code="model_timeout"), ("unsettled", None, "model_timeout")),
        ({}, Outcome(error_code="request_interrupted"), ("unsettled", None, "request_interrupted")),
        (
            {"pricing": None, "basis": "unpriced", "reserved_cost_usd": None},
            Outcome(response=ModelResponse(model_id=MODEL, text="x", input_tokens=3)),
            ("unsettled", None, "unpriced"),
        ),
        (
            {"pricing": ledger.MOCK_PRICING, "basis": "zero_price", "reserved_cost_usd": 0},
            Outcome(response=ModelResponse(model_id=MOCK_MODEL, text="x")),
            ("settled", Decimal(0), None),
        ),
    ],
)
def test_outcomes_never_turn_an_unknown_charge_into_zero(
    fields: dict[str, Any], outcome: Outcome, expected: tuple[Any, ...]
) -> None:
    call = row(**fields)
    ledger.apply_outcome(call, outcome)
    assert (call.status, call.actual_cost_usd, call.unsettled_reason) == expected
    assert call.lease_expires_at is None and call.finished_at is not None
    # A reconciliation prepared against the earlier state now conflicts.
    assert call.revision == 1


def test_charges_above_the_reservation_are_kept_and_logged(caplog) -> None:
    call = row(reserved_cost_usd=Decimal("0.000001"))
    response = ModelResponse(
        model_id=MODEL, text="x", input_tokens=10, output_tokens=0, request_id="resp_123"
    )
    with caplog.at_level(logging.WARNING, logger="evalforge.accounting"):
        ledger.apply_outcome(call, Outcome(response=response))
    assert (call.status, call.actual_cost_usd) == ("settled", Decimal("0.00001"))
    assert call.provider_request_id == "resp_123"
    assert "provider_call.reservation_exceeded" in caplog.text
    # Production logs are JSON: the call and basis must survive formatting.
    event = json.loads(JsonFormatter().format(caplog.records[-1]))
    assert (event["call_id"], event["basis"]) == (str(call.id), "request_estimate")
    totals = ledger.row_totals(call)
    assert (totals.exceeded_calls, totals.exceeded_usd) == (1, Decimal("0.000009"))


def test_each_call_counts_in_exactly_one_charge_group() -> None:
    rows = [
        row(status="released"),
        row(status="reserved"),
        row(status="dispatched", reserved_cost_usd=Decimal(2)),
        row(status="settled", actual_cost_usd=Decimal("0.5"), input_tokens=1, output_tokens=1),
        row(status="reconciled", actual_cost_usd=Decimal("0.25"), input_tokens=1, output_tokens=0),
        row(status="unsettled", basis="context_limit", reserved_cost_usd=Decimal(3)),
        row(status="unsettled", basis="request_estimate", reserved_cost_usd=Decimal(4)),
    ]
    totals = ledger.rows_totals(rows)
    assert totals.calls == 6
    assert (totals.known_usd, totals.known_calls) == (Decimal("0.75"), 2)
    assert (totals.reserved_usd, totals.reserved_calls) == (Decimal(3), 2)
    assert (totals.unsettled_usd, totals.unsettled_calls) == (Decimal(3), 1)
    assert totals.unknown_calls == 1
    assert totals.committed_usd == Decimal("6.75")
    # Token totals are unknown while any counted call lacks usage.
    assert totals.input_tokens is None


def test_budget_rule_reserves_before_dispatch() -> None:
    spent = CostTotals(known_usd=Decimal("0.4"), known_calls=1, calls=1)
    assert ledger.budget_error(spent, Decimal("0.6"), Decimal(1)) is None
    assert ledger.budget_error(spent, Decimal("0.60000001"), Decimal(1)) == "cost_budget_exhausted"
    assert ledger.budget_error(spent, None, Decimal(1)) == "cost_unavailable"
    unknown = spent + CostTotals(calls=1, unknown_calls=1)
    assert ledger.budget_error(unknown, Decimal(0), Decimal(1)) == "cost_unavailable"


def attempt(number: int, metrics: CallMetrics | None, judge: CallMetrics | None) -> AttemptRead:
    now = datetime.now(UTC)
    return AttemptRead(
        number=number,
        repeat=1,
        status="succeeded",
        requested_model_id=MODEL,
        reported_model_id=MODEL,
        http_status=None,
        trace_id=None,
        output="4",
        error=None,
        started_at=now,
        finished_at=now,
        metrics=metrics,
        judge_started_at=now if judge is not None else None,
        grades=[
            Grade(
                grader_version_id="rubric_judge_v1",
                status="graded",
                passed=True,
                score=1,
                reason="Matches.",
                requested_model_id=MODEL,
                metrics=judge,
            )
        ]
        if judge is not None
        else None,
    )


def run_read(limit: str | None) -> RunRead:
    manifest = RunManifest.model_validate(
        {
            "target": {
                "target_id": str(uuid4()),
                "revision_id": str(uuid4()),
                "name": "Target",
                "version": 1,
                "model_id": MODEL,
            },
            "dataset": {
                "dataset_id": str(uuid4()),
                "version_id": str(uuid4()),
                "name": "Dataset",
                "version": 1,
                "case_count": 1,
            },
            "budget": {"max_cost_usd": limit},
        }
    )
    now = datetime.now(UTC)
    return RunRead(
        id=uuid4(),
        project_id=uuid4(),
        status="completed",
        manifest=manifest,
        rerun_of_id=None,
        created_at=now,
        started_at=now,
        finished_at=now,
        error=None,
    )


def case(*attempts: AttemptRead) -> CaseRead:
    return CaseRead(
        case=DatasetCase.model_validate(
            {
                "id": "arithmetic",
                "title": "Arithmetic",
                "input": {"messages": [{"role": "user", "content": "What is 2 + 2?"}]},
                "expected": {"reference_answer": "4"},
            }
        ),
        status="pass",
        grades=[],
        attempt=attempts[0],
        attempts=list(attempts),
    )


def test_run_metrics_combine_ledger_and_legacy_calls_without_double_counting() -> None:
    known = CallMetrics(input_tokens=1, output_tokens=1, estimated_cost_usd=Decimal(2))
    unknown = CallMetrics()
    # Attempt 1 predates the ledger. Attempt 2 has a ledger row for its target call only.
    cases = [case(attempt(1, known, unknown), attempt(2, known, None))]
    rows = [
        row(
            status="settled",
            case_id="arithmetic",
            repeat=1,
            attempt_number=2,
            actual_cost_usd=Decimal("2"),
            input_tokens=1,
            output_tokens=1,
        )
    ]
    metrics = run_metrics(run_read("10"), cases, rows)
    assert metrics.external_calls == 3
    assert (metrics.known_cost_usd, metrics.known_cost_calls) == (Decimal(4), 2)
    assert metrics.unknown_cost_calls == 1
    assert metrics.estimated_cost_usd is None
    assert metrics.available_budget_usd is None
    assert metrics.cost_limit_usd == Decimal(10)

    rows.append(
        row(
            status="dispatched",
            case_id="arithmetic",
            repeat=1,
            attempt_number=1,
            purpose="judge",
            reserved_cost_usd=Decimal("1.5"),
        )
    )
    covered = run_metrics(run_read("10"), cases, rows)
    # The judge row replaces the legacy judge metrics of attempt 1.
    assert covered.unknown_cost_calls == 0
    assert (covered.reserved_cost_usd, covered.reserved_calls) == (Decimal("1.5"), 1)
    assert covered.available_budget_usd == Decimal("4.5")
    assert covered.estimated_cost_usd is None


def report(metrics: RunMetrics) -> list[str]:
    return markdown_report(
        RunReport(
            run_id=UUID(int=1),
            status="running",
            cases=CaseCounts(
                total=1, passed=0, failed=0, errors=0, skipped=0, pending=0, running=1
            ),
            release=ReleaseResult(
                verdict="blocked",
                planned_repeats=1,
                fully_graded_repeats=0,
                planned_case_pass_rate=0,
                blocked_critical_case_ids=[],
            ),
            metrics=metrics,
            findings=[],
        )
    ).splitlines()


def test_report_separates_known_reserved_unsettled_and_unknown_costs() -> None:
    lines = report(
        RunMetrics(
            external_calls=5,
            known_cost_usd=Decimal("0.00000015"),
            known_cost_calls=1,
            unknown_cost_calls=1,
            reserved_cost_usd=Decimal("0.25"),
            reserved_calls=1,
            unsettled_cost_usd=Decimal("1.5"),
            unsettled_cost_calls=1,
            exceeded_reservation_calls=1,
            exceeded_reservation_usd=Decimal("0.1"),
            cost_limit_usd=Decimal("3"),
        )
    )
    for line in (
        "- Estimated total cost Unavailable",
        "- Calls with unknown cost 1 of 5",
        "- Known actual cost 0.00000015 USD from 1 calls",
        "- Active reservations 0.25 USD for 1 calls",
        "- Unsettled calls held at their reserved maximum 1.5 USD for 1 calls",
        "- Calls charged above their reservation 1, 0.1 USD over the reserved amounts",
        "- Cost limit 3 USD · Available unavailable while some call costs are unknown",
    ):
        assert line in lines
    plain = report(RunMetrics(external_calls=1, known_cost_usd=Decimal(0), unknown_cost_calls=0))
    assert not any(line.startswith(("- Cost limit", "- Calls charged")) for line in plain)


@pytest.mark.parametrize(
    "changes",
    [
        {"actual_cost_usd": "-0.01"},
        {"actual_cost_usd": "NaN"},
        {"actual_cost_usd": "0.0000000000001"},
        {"actual_cost_usd": "10000.01"},
        {"evidence": "   "},
        {"evidence": "invoice\u0000"},
        {"evidence": "x" * 2001},
        {"revision": -1},
        {"input_tokens": -1},
        {"unexpected": True},
    ],
)
def test_reconciliation_requires_valid_evidence_and_cost(changes: dict[str, Any]) -> None:
    body = {"revision": 0, "actual_cost_usd": "0.000000000001", "evidence": "Invoice 7.", **changes}
    with pytest.raises(ValidationError):
        ReconciliationCreate.model_validate(body)


def test_reconciliation_keeps_twelve_decimal_places() -> None:
    body = {"revision": 0, "actual_cost_usd": "0.000000000001", "evidence": " Invoice 7. "}
    parsed = ReconciliationCreate.model_validate(body)
    assert parsed.actual_cost_usd == Decimal("1E-12")
    assert parsed.evidence == "Invoice 7."


def test_legacy_reconciliation_names_one_historical_call() -> None:
    base = {"actual_cost_usd": "1", "evidence": "Invoice."}
    attempt_fields = {"run_id": str(uuid4()), "case_id": "a", "repeat": 1, "attempt_number": 1}
    LegacyReconciliationCreate.model_validate({**base, "purpose": "target", **attempt_fields})
    LegacyReconciliationCreate.model_validate(
        {**base, "purpose": "optimizer", "refinement_job_id": str(uuid4())}
    )
    for invalid in (
        {"purpose": "judge", **attempt_fields, "repeat": None},
        {"purpose": "optimizer", **attempt_fields, "refinement_job_id": str(uuid4())},
        {"purpose": "optimizer"},
        {"purpose": "draft", **attempt_fields},
    ):
        with pytest.raises(ValidationError):
            LegacyReconciliationCreate.model_validate({**base, **invalid})


class Recorder(Meter):
    async def open(self, request: ModelRequest) -> UUID:
        return uuid4()


class Provider:
    def __init__(self, result: BaseException | ModelResponse) -> None:
        self.result = result
        self.calls = 0

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def test_meter_records_every_outcome_including_interruptions() -> None:
    response = ModelResponse(model_id=MODEL, text="x", input_tokens=1, output_tokens=1)

    async def scenario() -> list[Outcome]:
        meter = Recorder()
        with metering(meter):
            assert await send(Provider(response), request()) is response
            with pytest.raises(GatewayError):
                await send(Provider(GatewayError("model_unavailable", "x", sent=False)), request())
            with pytest.raises(asyncio.CancelledError):
                await send(Provider(asyncio.CancelledError()), request())
        return [outcome for _, outcome in meter.pending]

    first, unsent, cancelled = asyncio.run(scenario())
    assert first.response is not None and first.sent
    assert (unsent.error_code, unsent.sent) == ("model_unavailable", False)
    # A cancelled request may already have reached the provider.
    assert (cancelled.error_code, cancelled.sent) == ("request_interrupted", True)


def test_send_without_a_meter_is_refused_before_dispatch(caplog: pytest.LogCaptureFixture) -> None:
    response = ModelResponse(model_id=MODEL, text="x", input_tokens=1, output_tokens=1)
    for model_id in (MODEL, MOCK_MODEL):
        provider = Provider(response)
        with caplog.at_level(logging.ERROR, logger="evalforge.accounting"):
            with pytest.raises(UnmeteredCall):
                asyncio.run(send(provider, request().model_copy(update={"model_id": model_id})))
        # Nothing left the process, so there is nothing the ledger failed to record.
        assert provider.calls == 0
    assert [record.message for record in caplog.records] == ["provider_call.unmetered"] * 2
    assert json.loads(JsonFormatter().format(caplog.records[0]))["model_id"] == MODEL


def test_tests_can_opt_out_of_metering_explicitly_and_only_within_the_block() -> None:
    response = ModelResponse(model_id=MODEL, text="x", input_tokens=1, output_tokens=1)
    provider = Provider(response)

    async def scenario() -> None:
        with unmetered_calls_for_tests():
            assert await send(provider, request()) is response
        with pytest.raises(UnmeteredCall):
            await send(provider, request())

    asyncio.run(scenario())
    assert provider.calls == 1


APP = Path(__file__).resolve().parents[1] / "app"
# The only code allowed to call a gateway directly. Meter.call is what send() uses; the run
# executor reserves and commits dispatch before its own call; MockTarget is a local fixture.
DIRECT_GATEWAY_CALLS = {
    ("accounting/ledger.py", "call"),
    ("accounting/ledger.py", "send"),
    ("evaluations/runner.py", "execute_target"),
    ("gateway/mock.py", "execute"),
}


def direct_gateway_calls() -> set[tuple[str, str]]:
    found = set()
    for path in APP.rglob("*.py"):
        tree = ast.parse(path.read_text(), str(path))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(function):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "generate"
                ):
                    found.add((path.relative_to(APP).as_posix(), function.name))
    return found


def test_application_code_cannot_bypass_the_ledger() -> None:
    assert direct_gateway_calls() == DIRECT_GATEWAY_CALLS
    opt_outs = [
        path.relative_to(APP).as_posix()
        for path in APP.rglob("*.py")
        if "unmetered_calls_for_tests" in path.read_text()
    ]
    assert opt_outs == ["accounting/ledger.py"]

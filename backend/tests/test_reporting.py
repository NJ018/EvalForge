import re
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from backend.app.evaluations.grading import exact_match
from backend.app.evaluations.schemas import (
    AttemptRead,
    CaseRead,
    DatasetCase,
    ReleaseResult,
    RunDetail,
    RunManifest,
    RunMetrics,
)
from backend.app.reporting.analysis import analyze_failures, case_symptoms
from backend.app.reporting.report import markdown_report, metric
from backend.app.reporting.schemas import CaseCounts, ReportComparison, RunReport

SCIENTIFIC = re.compile(r"\d[eE][+-]?\d")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "Unavailable"),
        (0, "0"),
        (999, "999"),
        (1_000_000, "1,000,000"),
        (2_150_000, "2,150,000"),
        (123456.78, "123,456.78"),
        (12.3456789, "12.346"),
        (1.5, "1.5"),
        (10_000_000.0, "10,000,000"),
        (0.00001234, "0.00001234"),
        (-0.0001, "-0.0001"),
        (-0.0, "0"),
        (Decimal("0.00000015"), "0.00000015"),
        (Decimal("1.5E-7"), "0.00000015"),
        (Decimal("7.5E-11"), "0.000000000075"),
        (Decimal("0E-8"), "0"),
        (Decimal("-1.5E-7"), "-0.00000015"),
        (Decimal("12345.67890000"), "12,345.6789"),
        (Decimal("100"), "100"),
    ],
)
def test_metrics_use_fixed_notation_and_keep_small_values(
    value: int | float | Decimal | None, expected: str
) -> None:
    assert metric(value) == expected


def large_report() -> RunReport:
    # Fixed IDs contain no hex letter e, so the notation check cannot match them.
    return RunReport(
        run_id=UUID(int=1),
        status="completed",
        cases=CaseCounts(
            total=100, passed=90, failed=10, errors=0, skipped=0, pending=0, running=0
        ),
        release=ReleaseResult(
            verdict="blocked",
            reasons=["The case pass rate is below the release threshold."],
            planned_repeats=500,
            fully_graded_repeats=500,
            planned_case_pass_rate=0.9,
            blocked_critical_case_ids=[],
        ),
        metrics=RunMetrics(
            duration_seconds=123456.78,
            target_latency_ms_average=1234.5,
            external_calls=1500,
            input_tokens=2_150_000,
            output_tokens=1_000_000,
            estimated_cost_usd=Decimal("0.00000015"),
            known_cost_usd=Decimal("0.00000015"),
            unknown_cost_calls=0,
        ),
        findings=[],
        comparison=ReportComparison(
            baseline_run_id=UUID(int=2),
            baseline_pass_rate=0.8,
            pass_rate_delta=0.1,
            grading_coverage_delta=1 / 3,
            cost_delta_usd=Decimal("-1.5E-7"),
            latency_delta_ms=0.0004,
            input_tokens_delta=1_250_000,
            output_tokens_delta=-1_000_000,
            changed_cases=[],
            regressed_case_ids=[],
            improved_case_ids=[],
            new_critical_failure_ids=[],
            resolved_critical_failure_ids=[],
        ),
    )


def test_markdown_report_has_no_scientific_notation_or_zeroed_costs() -> None:
    text = markdown_report(large_report())
    assert not SCIENTIFIC.search(text)
    for line in (
        "- Run duration 123,456.78 seconds",
        "- Average measured target latency 1,234.5 ms",
        "- Estimated total cost 0.00000015 USD",
        "- Recorded input tokens 2,150,000",
        "- Recorded output tokens 1,000,000",
        "- Calls with unknown cost 0 of 1500",
        "- Coverage change 33.333 percentage points",
        "- Estimated cost change -0.00000015 USD",
        "- Average latency change 0.0004 ms",
    ):
        assert line in text.splitlines()


def failed_run(reference: str | None, output: str) -> RunDetail:
    now = datetime.now(UTC)
    grade = exact_match(output, reference)
    attempt = AttemptRead(
        number=1,
        repeat=1,
        status="succeeded",
        requested_model_id="mock/fixture-v1",
        reported_model_id="mock/fixture-v1",
        http_status=None,
        trace_id=None,
        output=output,
        error=None,
        started_at=now,
        finished_at=now,
        metrics=None,
        judge_started_at=None,
        grades=[grade],
    )
    case = CaseRead(
        case=DatasetCase.model_validate(
            {
                "id": "reference-check",
                "title": "Reference check",
                "input": {"messages": [{"role": "user", "content": "What is 2 + 2?"}]},
                "expected": {"reference_answer": reference},
            }
        ),
        status="fail" if grade.passed is False else "error",
        grades=[grade],
        attempt=attempt,
        attempts=[attempt],
    )
    manifest = RunManifest.model_validate(
        {
            "target": {
                "target_id": str(uuid4()),
                "revision_id": str(uuid4()),
                "name": "Target",
                "version": 1,
                "model_id": "mock/fixture-v1",
            },
            "dataset": {
                "dataset_id": str(uuid4()),
                "version_id": str(uuid4()),
                "name": "Dataset",
                "version": 1,
                "case_count": 1,
            },
        }
    )
    return RunDetail(
        id=uuid4(),
        project_id=uuid4(),
        status="completed",
        manifest=manifest,
        rerun_of_id=None,
        created_at=now,
        started_at=now,
        finished_at=now,
        error=None,
        cases=[case],
        result=ReleaseResult(
            verdict="blocked",
            planned_repeats=1,
            fully_graded_repeats=0,
            planned_case_pass_rate=0,
            blocked_critical_case_ids=[],
        ),
        metrics=RunMetrics(external_calls=1, unknown_cost_calls=0),
    )


@pytest.mark.parametrize("reference", [None, "", "   ", "\n\t "])
def test_missing_reference_is_a_dataset_finding_not_a_grader_failure(
    reference: str | None,
) -> None:
    run = failed_run(reference, "4")
    assert [code for code, _ in case_symptoms(run.cases[0], run)] == ["missing_reference"]
    assert [finding.code for finding in analyze_failures(run)] == ["missing_reference"]


def test_valid_reference_with_a_wrong_answer_is_a_quality_mismatch() -> None:
    run = failed_run(" 4 ", "5")
    assert [code for code, _ in case_symptoms(run.cases[0], run)] == ["quality_mismatch"]


def test_valid_reference_without_usable_output_remains_a_grader_failure() -> None:
    run = failed_run("4", "   ")
    assert [code for code, _ in case_symptoms(run.cases[0], run)] == ["grading_failure"]

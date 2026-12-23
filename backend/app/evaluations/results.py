from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

from backend.app.accounting.ledger import call_key, legacy_attempt_totals, rows_totals
from backend.app.db.models import ProviderCall
from backend.app.evaluations.evidence import final_attempts, required_output_graders, trace_covered
from backend.app.evaluations.schemas import (
    TERMINAL_RUNS,
    CaseRead,
    ComparisonCase,
    ReleaseResult,
    RunComparison,
    RunDetail,
    RunManifest,
    RunMetrics,
    RunRead,
)


def release_result(run: RunRead, cases: list[CaseRead]) -> ReleaseResult:
    covered = 0
    for case in cases:
        required = required_output_graders(case, run.manifest)
        for attempt in final_attempts(case):
            graded = {
                grade.grader_version_id
                for grade in attempt.grades or []
                if grade.status == "graded" and grade.passed is not None
            }
            if (
                attempt.status == "succeeded"
                and required <= graded
                and trace_covered(case, attempt)
            ):
                covered += 1
    planned = len(cases) * run.manifest.execution.repeats_per_case
    critical = [
        case.case.id for case in cases if case.case.severity == "critical" and case.status != "pass"
    ]
    pass_rate = sum(case.status == "pass" for case in cases) / len(cases) if cases else 0.0
    result = ReleaseResult(
        verdict="pending",
        planned_repeats=planned,
        fully_graded_repeats=covered,
        planned_case_pass_rate=pass_rate,
        blocked_critical_case_ids=critical,
    )
    if run.status in TERMINAL_RUNS:
        if run.status != "completed":
            result.reasons.append("The run did not complete.")
        if covered != planned or planned == 0:
            result.reasons.append("Every planned repeat needs all required grades.")
        if critical:
            result.reasons.append("Every repeat of a critical case must pass.")
        if pass_rate < run.manifest.release.minimum_pass_rate:
            result.reasons.append("The case pass rate is below the release threshold.")
        result.verdict = "blocked" if result.reasons else "pass"
    return result


def run_metrics(
    run: RunRead, cases: list[CaseRead], calls: Sequence[ProviderCall] = ()
) -> RunMetrics:
    """Summarize a run's charges from its ledger rows and from metrics of pre-ledger calls."""
    latencies = [
        attempt.metrics.latency_ms
        for case in cases
        for attempt in case.attempts
        if attempt.metrics is not None and attempt.metrics.latency_ms is not None
    ]
    covered = {call_key(row) for row in calls}
    totals = rows_totals(calls)
    for case in cases:
        # Calls recorded before the ledger existed have no row, so neither source double counts.
        totals += legacy_attempt_totals(case.case.id, case.attempts, covered)
    duration = None
    if run.started_at is not None:
        duration = max(0, ((run.finished_at or datetime.now(UTC)) - run.started_at).total_seconds())
    limit = run.manifest.budget.max_cost_usd
    exact = totals.calls > 0 and totals.known_calls == totals.calls
    return RunMetrics(
        duration_seconds=duration,
        target_latency_ms_average=sum(latencies) / len(latencies) if latencies else None,
        external_calls=totals.calls,
        input_tokens=totals.input_tokens if totals.calls else None,
        output_tokens=totals.output_tokens if totals.calls else None,
        estimated_cost_usd=totals.known_usd if exact else None,
        known_cost_usd=totals.known_usd if totals.known_calls else None,
        unknown_cost_calls=totals.unknown_calls,
        known_cost_calls=totals.known_calls,
        reserved_cost_usd=totals.reserved_usd,
        reserved_calls=totals.reserved_calls,
        unsettled_cost_usd=totals.unsettled_usd,
        unsettled_cost_calls=totals.unsettled_calls,
        exceeded_reservation_calls=totals.exceeded_calls,
        exceeded_reservation_usd=totals.exceeded_usd,
        cost_limit_usd=limit,
        available_budget_usd=max(Decimal(0), limit - totals.committed_usd)
        if limit is not None and not totals.unknown_calls
        else None,
    )


def compatibility_issues(current: RunManifest, baseline: RunManifest) -> list[str]:
    issues = []
    if current.dataset.version_id != baseline.dataset.version_id:
        issues.append("The dataset versions differ.")
    if (current.deterministic_grader, current.judge_grader, current.judge) != (
        baseline.deterministic_grader,
        baseline.judge_grader,
        baseline.judge,
    ):
        issues.append("The grader settings differ.")
    target_timeout = (
        current.target.http.timeout_seconds
        if current.target.http
        else current.execution.timeout_seconds
    )
    baseline_timeout = (
        baseline.target.http.timeout_seconds
        if baseline.target.http
        else baseline.execution.timeout_seconds
    )
    if current.execution != baseline.execution or target_timeout != baseline_timeout:
        issues.append("The execution policies differ.")
    return issues


def comparison_signature(case: CaseRead) -> tuple[object, ...]:
    attempts = final_attempts(case)
    keys = {(attempt.repeat, attempt.number) for attempt in attempts}
    evidence = [
        (
            item.repeat,
            item.complete,
            [
                (
                    grade.evaluator_id,
                    grade.status,
                    [(finding.code, finding.status) for finding in grade.findings],
                    grade.metrics,
                )
                for grade in item.grades
            ],
        )
        for item in case.evidence
        if (item.repeat, item.number) in keys and item.grades
    ]
    return (
        case.status,
        [item.output for item in attempts],
        [[(grade.status, grade.score) for grade in item.grades or []] for item in attempts],
        evidence,
    )


def compare_results(current: RunDetail, prior: RunDetail) -> RunComparison:
    prior_cases = {case.case.id: case for case in prior.cases}
    changes = []
    for case in current.cases:
        previous = prior_cases[case.case.id]
        if comparison_signature(previous) != comparison_signature(case):
            changes.append(
                ComparisonCase(
                    case_id=case.case.id,
                    title=case.case.title,
                    baseline_status=previous.status,
                    candidate_status=case.status,
                    baseline_outputs=[item.output for item in final_attempts(previous)],
                    candidate_outputs=[item.output for item in final_attempts(case)],
                )
            )
    return RunComparison(
        baseline_run_id=prior.id,
        candidate_run_id=current.id,
        baseline_pass_rate=prior.result.planned_case_pass_rate,
        candidate_pass_rate=current.result.planned_case_pass_rate,
        changed_cases=changes,
    )

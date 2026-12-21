from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal

from backend.app.evaluations.evidence import final_attempts, required_output_graders, trace_covered
from backend.app.evaluations.schemas import (
    TERMINAL_RUNS,
    CallMetrics,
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


def sum_tokens(values: Iterable[int | None]) -> int | None:
    total = 0
    for value in values:
        if value is None:
            return None
        total += value
    return total


def run_metrics(run: RunRead, cases: list[CaseRead]) -> RunMetrics:
    calls: list[CallMetrics] = []
    latencies = []
    for case in cases:
        for attempt in case.attempts:
            target = attempt.metrics or CallMetrics()
            calls.append(target)
            if target.latency_ms is not None:
                latencies.append(target.latency_ms)
            for grade in attempt.grades or []:
                if grade.metrics is not None:
                    calls.append(grade.metrics)
                elif grade.requested_model_id is not None and attempt.judge_started_at is None:
                    # Historic judged attempts predate persisted metrics.
                    calls.append(CallMetrics())
            if attempt.judge_started_at is not None and attempt.grades is None:
                calls.append(CallMetrics())
    known = [call.estimated_cost_usd for call in calls if call.estimated_cost_usd is not None]
    known_cost = sum(known, Decimal(0)) if known else None
    unknown = len(calls) - len(known)
    duration = None
    if run.started_at is not None:
        duration = max(0, ((run.finished_at or datetime.now(UTC)) - run.started_at).total_seconds())
    return RunMetrics(
        duration_seconds=duration,
        target_latency_ms_average=sum(latencies) / len(latencies) if latencies else None,
        external_calls=len(calls),
        input_tokens=sum_tokens(call.input_tokens for call in calls) if calls else None,
        output_tokens=sum_tokens(call.output_tokens for call in calls) if calls else None,
        estimated_cost_usd=None if unknown else known_cost,
        known_cost_usd=known_cost,
        unknown_cost_calls=unknown,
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

from collections import Counter
from decimal import Decimal

from backend.app.evaluations.results import compare_results
from backend.app.evaluations.schemas import EXACT_MATCH, RUBRIC_JUDGE, RunDetail
from backend.app.reporting.analysis import analyze_failures
from backend.app.reporting.schemas import CaseCounts, ReportChange, ReportComparison, RunReport


def delta[Value: (int, float, Decimal)](
    current: Value | None, baseline: Value | None
) -> Value | None:
    if current is None or baseline is None:
        return None
    return current - baseline


def comparison_report(run: RunDetail, baseline: RunDetail) -> ReportComparison:
    comparison = compare_results(run, baseline)
    current = run.result
    previous = baseline.result
    current_coverage = (
        current.fully_graded_repeats / current.planned_repeats if current.planned_repeats else None
    )
    previous_coverage = (
        previous.fully_graded_repeats / previous.planned_repeats
        if previous.planned_repeats
        else None
    )
    current_critical = set(current.blocked_critical_case_ids)
    previous_critical = set(previous.blocked_critical_case_ids)
    return ReportComparison(
        baseline_run_id=baseline.id,
        baseline_pass_rate=comparison.baseline_pass_rate,
        pass_rate_delta=comparison.candidate_pass_rate - comparison.baseline_pass_rate,
        grading_coverage_delta=delta(current_coverage, previous_coverage),
        cost_delta_usd=delta(run.metrics.estimated_cost_usd, baseline.metrics.estimated_cost_usd),
        latency_delta_ms=delta(
            run.metrics.target_latency_ms_average, baseline.metrics.target_latency_ms_average
        ),
        input_tokens_delta=delta(run.metrics.input_tokens, baseline.metrics.input_tokens),
        output_tokens_delta=delta(run.metrics.output_tokens, baseline.metrics.output_tokens),
        changed_cases=[
            ReportChange(
                case_id=item.case_id,
                baseline_status=item.baseline_status,
                candidate_status=item.candidate_status,
            )
            for item in comparison.changed_cases
        ],
        regressed_case_ids=[
            item.case_id
            for item in comparison.changed_cases
            if item.baseline_status == "pass" and item.candidate_status in {"fail", "error"}
        ],
        improved_case_ids=[
            item.case_id
            for item in comparison.changed_cases
            if item.baseline_status in {"fail", "error"} and item.candidate_status == "pass"
        ],
        new_critical_failure_ids=sorted(current_critical - previous_critical),
        resolved_critical_failure_ids=sorted(previous_critical - current_critical),
    )


def generate_report(run: RunDetail, baseline: RunDetail | None = None) -> RunReport:
    counts = Counter(case.status for case in run.cases)
    return RunReport(
        run_id=run.id,
        status=run.status,
        cases=CaseCounts(
            total=len(run.cases),
            passed=counts["pass"],
            failed=counts["fail"],
            errors=counts["error"],
            skipped=counts["skipped"],
            pending=counts["pending"],
            running=counts["running"],
        ),
        release=run.result,
        metrics=run.metrics,
        findings=analyze_failures(run),
        comparison=comparison_report(run, baseline) if baseline else None,
    )


def sanitized_report(report: RunReport, run: RunDetail) -> RunReport:
    """Keep metrics and taxonomy text while replacing user-supplied evidence identifiers."""
    safe = report.model_copy(deep=True)
    aliases = {case.case.id: f"case-{position:03}" for position, case in enumerate(run.cases, 1)}
    safe.release.blocked_critical_case_ids = [
        aliases[item] for item in safe.release.blocked_critical_case_ids
    ]
    for finding in safe.findings:
        finding.affected_case_ids = [aliases[item] for item in finding.affected_case_ids]
        for evidence in finding.evidence:
            if evidence.case_id is not None:
                evidence.case_id = aliases[evidence.case_id]
            evidence.event_id = None
            evidence.chunk_id = None
            if evidence.check_id not in {
                EXACT_MATCH,
                RUBRIC_JUDGE,
                "rag.v1",
                "trajectory.v1",
                "safety.v1",
            }:
                evidence.check_id = None
    if comparison := safe.comparison:
        for change in comparison.changed_cases:
            change.case_id = aliases[change.case_id]
        comparison.regressed_case_ids = [aliases[item] for item in comparison.regressed_case_ids]
        comparison.improved_case_ids = [aliases[item] for item in comparison.improved_case_ids]
        comparison.new_critical_failure_ids = [
            aliases[item] for item in comparison.new_critical_failure_ids
        ]
        comparison.resolved_critical_failure_ids = [
            aliases[item] for item in comparison.resolved_critical_failure_ids
        ]
    return safe


def plain_number(value: int | float | Decimal) -> str:
    """Write a metric in fixed notation without letting a small nonzero value become zero."""
    if isinstance(value, int):
        text = f"{value:,}"
    elif isinstance(value, Decimal):
        # Costs keep every recorded digit, so a fraction of a cent stays visible.
        text = f"{value.normalize():,f}"
    else:
        # Durations, latencies, and percentage points are meaningful to a thousandth.
        text = f"{value:,.3f}".rstrip("0").rstrip(".")
        if value and text in {"0", "-0"}:
            text = f"{Decimal(repr(value)):,f}"
    return "0" if text == "-0" else text


def metric(value: int | float | Decimal | None, suffix: str = "") -> str:
    if value is None:
        return "Unavailable"
    return f"{plain_number(value)}{suffix}"


def markdown_report(report: RunReport) -> str:
    counts = report.cases
    release = report.release
    measures = report.metrics
    lines = [
        "# Evaluation report",
        "",
        f"Run `{report.run_id}`",
        f"Execution **{report.status.replace('_', ' ')}** · Release **{release.verdict}**",
        "",
        "## Results",
        "",
        "| Cases | Passed | Failed | Errors | Skipped | Pending | Running |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        f"| {counts.total} | {counts.passed} | {counts.failed} | {counts.errors} | "
        f"{counts.skipped} | {counts.pending} | {counts.running} |",
        "",
        f"Planned-case pass rate {release.planned_case_pass_rate:.1%}",
        f"Required grades {release.fully_graded_repeats} of {release.planned_repeats} repeats",
        "",
        *[f"- {reason}" for reason in release.reasons],
        "",
        "## Latency and cost",
        "",
        f"- Run duration {metric(measures.duration_seconds, ' seconds')}",
        f"- Average measured target latency {metric(measures.target_latency_ms_average, ' ms')}",
        f"- Estimated total cost {metric(measures.estimated_cost_usd, ' USD')}",
        f"- Recorded input tokens {metric(measures.input_tokens)}",
        f"- Recorded output tokens {metric(measures.output_tokens)}",
        f"- Calls with unknown cost {measures.unknown_cost_calls} of {measures.external_calls}",
        f"- Known actual cost {metric(measures.known_cost_usd or Decimal(0), ' USD')} from "
        f"{measures.known_cost_calls} calls",
        f"- Active reservations {metric(measures.reserved_cost_usd, ' USD')} for "
        f"{measures.reserved_calls} calls",
        f"- Unsettled calls held at their reserved maximum "
        f"{metric(measures.unsettled_cost_usd, ' USD')} for {measures.unsettled_cost_calls} calls",
        *(
            [
                f"- Calls charged above their reservation {measures.exceeded_reservation_calls}, "
                f"{metric(measures.exceeded_reservation_usd, ' USD')} over the reserved amounts"
            ]
            if measures.exceeded_reservation_calls
            else []
        ),
        *(
            [
                f"- Cost limit {metric(measures.cost_limit_usd, ' USD')} · Available "
                + (
                    metric(measures.available_budget_usd, " USD")
                    if measures.available_budget_usd is not None
                    else "unavailable while some call costs are unknown"
                )
            ]
            if measures.cost_limit_usd is not None
            else []
        ),
    ]
    if comparison := report.comparison:
        coverage_delta = comparison.grading_coverage_delta
        coverage_points = None if coverage_delta is None else coverage_delta * 100
        lines.extend(
            [
                "",
                "## Baseline comparison",
                "",
                f"Baseline `{comparison.baseline_run_id}`",
                f"- Pass rate change {comparison.pass_rate_delta * 100:+.1f} percentage points",
                f"- Coverage change {metric(coverage_points, ' percentage points')}",
                f"- Estimated cost change {metric(comparison.cost_delta_usd, ' USD')}",
                f"- Average latency change {metric(comparison.latency_delta_ms, ' ms')}",
                f"- Regressions {len(comparison.regressed_case_ids)}",
                f"- Improvements {len(comparison.improved_case_ids)}",
                f"- New critical failures {len(comparison.new_critical_failure_ids)}",
                f"- Resolved critical failures {len(comparison.resolved_critical_failure_ids)}",
                "",
            ]
        )
        if comparison.changed_cases:
            lines.extend(["| Case | Baseline | Candidate |", "| --- | --- | --- |"])
            lines.extend(
                f"| {change.case_id} | {change.baseline_status} | {change.candidate_status} |"
                for change in comparison.changed_cases
            )
    lines.extend(["", "## Failure analysis", ""])
    if not report.findings:
        lines.append("No failure findings were recorded.")
    for finding in report.findings:
        cases = ", ".join(finding.affected_case_ids)
        lines.extend(
            [
                f"### {finding.category.title()} · {finding.severity}",
                "",
                finding.observation,
                f"Affected cases {cases}" if cases else "Run-level finding",
                "",
            ]
        )
        if finding.hypothesis:
            lines.append(f"Hypothesis ({finding.confidence} confidence) · {finding.hypothesis}")
        if finding.suggested_experiment:
            lines.append(f"Follow-up experiment · {finding.suggested_experiment}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"

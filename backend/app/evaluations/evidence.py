from backend.app.evaluations.schemas import (
    EXACT_MATCH,
    AttemptRead,
    CaseRead,
    CaseStatus,
    RunManifest,
)
from backend.app.evidence.evaluators import assess_evidence, trace_required
from backend.app.evidence.schemas import AttemptEvidence, TraceRead


def final_attempts(case: CaseRead) -> list[AttemptRead]:
    latest = {attempt.repeat: attempt for attempt in case.attempts}
    return list(latest.values())


def required_output_graders(case: CaseRead, manifest: RunManifest) -> set[str]:
    required: set[str] = set()
    if case.case.evidence is None or case.case.evidence.require_exact_match:
        required.add(EXACT_MATCH)
    if manifest.judge_grader is not None:
        required.add(manifest.judge_grader)
    return required


def trace_covered(case: CaseRead, attempt: AttemptRead) -> bool:
    policy = case.case.evidence
    if policy is None:
        return True
    review = next(
        (
            item
            for item in case.evidence
            if (item.repeat, item.number) == (attempt.repeat, attempt.number)
        ),
        None,
    )
    return (
        review is not None
        and bool(review.grades)
        and (review.complete or not trace_required(policy))
        and all(
            finding.status != "insufficient_evidence"
            for grade in review.grades
            for finding in grade.findings
        )
    )


def with_evidence(
    case: CaseRead,
    manifest: RunManifest,
    traces: dict[tuple[str, int, int], TraceRead],
) -> CaseRead:
    policy = case.case.evidence
    for attempt in case.attempts:
        trace = traces.get((case.case.id, attempt.repeat, attempt.number))
        if policy is None and trace is None:
            continue
        case.evidence.append(
            AttemptEvidence(
                repeat=attempt.repeat,
                number=attempt.number,
                trace_revision=trace.revision if trace else None,
                complete=trace.complete if trace else False,
                grades=assess_evidence(policy, trace, attempt.output),
            )
        )
    if policy is not None and case.status in {"pass", "fail", "error"}:
        case.status = evidence_status(case, manifest)
    return case


def evidence_status(case: CaseRead, manifest: RunManifest) -> CaseStatus:
    attempts = final_attempts(case)
    if len(attempts) != manifest.execution.repeats_per_case:
        return "error"
    required = required_output_graders(case, manifest)
    has_failure = incomplete = False
    for attempt in attempts:
        matching = {
            grade.grader_version_id: grade
            for grade in attempt.grades or []
            if grade.status == "graded" and grade.passed is not None
        }
        incomplete |= (
            attempt.status != "succeeded"
            or not required <= matching.keys()
            or not trace_covered(case, attempt)
        )
        has_failure |= any(matching[id].passed is False for id in required & matching.keys())
        has_failure |= any(
            grade.status == "fail"
            for review in case.evidence
            if (review.repeat, review.number) == (attempt.repeat, attempt.number)
            for grade in review.grades
        )
    return "fail" if has_failure else "error" if incomplete else "pass"

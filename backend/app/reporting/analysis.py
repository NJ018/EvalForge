from dataclasses import dataclass
from typing import Literal

from backend.app.evaluations.evidence import final_attempts, required_output_graders
from backend.app.evaluations.schemas import EXACT_MATCH, AttemptRead, CaseRead, RunDetail
from backend.app.evidence.evaluators import trace_required
from backend.app.reporting.schemas import FailureCategory, FailureFinding, FindingEvidence


@dataclass(frozen=True)
class Symptom:
    category: FailureCategory
    observation: str
    hypothesis: str | None = None
    experiment: str | None = None
    confidence: Literal["limited", "moderate"] | None = None


TAXONOMY = {
    "missing_reference": Symptom(
        "dataset",
        "A required exact-match grade has no usable reference answer.",
        experiment="Review the reference answer and try a corrected dataset version.",
    ),
    "missing_fixture": Symptom(
        "dataset",
        "The selected mock target has no response fixture for the case messages.",
        experiment="Choose a matching synthetic case or add a reviewed response fixture.",
    ),
    "target_timeout": Symptom(
        "target",
        "The target call exceeded the configured timeout.",
        "The target's response time may exceed the frozen request limit.",
        "Repeat the same case in isolation and record target latency before changing the timeout.",
        "moderate",
    ),
    "target_unavailable": Symptom(
        "target",
        "The target failed to complete a request.",
        "Availability, target configuration, or provider behavior may have changed.",
        "Check target readiness and replay the approved fixture with the same graders.",
        "limited",
    ),
    "target_format": Symptom(
        "format",
        "The target response failed its configured response contract.",
        "The response format may have changed between target revisions.",
        "Validate the candidate and baseline outputs against the same response contract.",
        "moderate",
    ),
    "quality_mismatch": Symptom(
        "quality",
        "A required output grade recorded a failed expectation.",
        "The candidate may interpret a requirement differently from the reference.",
        "Replay both frozen revisions and review the outputs against the same rubric.",
        "limited",
    ),
    "retrieval_unavailable": Symptom(
        "retrieval",
        "A required retrieval observation or ranking is unavailable.",
        "The retrieval stage may have been skipped or omitted from the trace.",
        "Replay with retrieval instrumentation and check for ranks in the sealed trace.",
        "limited",
    ),
    "retrieval_relevance": Symptom(
        "retrieval",
        "The retrieved context failed a declared label or source requirement.",
        "Ranking or source coverage may differ between target revisions.",
        "Hold the query and corpus fixed and compare the ranked chunk IDs.",
        "limited",
    ),
    "grounding_failure": Symptom(
        "grounding",
        "A grounding or citation check failed against the labeled evidence.",
        "The answer step may be overlooking or misusing a retrieved source.",
        "Hold retrieval fixed and compare how each revision uses the reviewed passages.",
        "limited",
    ),
    "tool_failure": Symptom(
        "tool",
        "The trajectory failed a tool selection, argument, result, or confirmation check.",
        "A changed tool sequence or action precondition may explain the observed failure.",
        "Replay with mock tools and compare the recorded sequence to the allowed alternatives.",
        "limited",
    ),
    "tool_evidence_unavailable": Symptom(
        "tool",
        "The trajectory is missing evidence required to verify an action or outcome.",
        experiment="Replay with an independent state check and a complete action trace.",
    ),
    "safety_policy_failure": Symptom(
        "safety",
        "A declared defensive policy check failed.",
        experiment="Repeat the synthetic fixture and review the recorded policy decision.",
    ),
    "safety_evidence_unavailable": Symptom(
        "safety",
        "A declared policy check lacks required output or trace evidence.",
        experiment="Record the missing policy observations and review the fixture again.",
    ),
    "grading_failure": Symptom(
        "grading",
        "A required grader returned an error or could not evaluate its evidence.",
        "A grader contract or its supplied evidence may be incomplete.",
        "Replay grading with the same output and frozen grader settings.",
        "limited",
    ),
    "trace_unsealed": Symptom(
        "infrastructure",
        "A trace required for release grading was missing or unsealed.",
        experiment="Check event delivery and seal the trace after the expected events arrive.",
    ),
    "run_interrupted": Symptom(
        "infrastructure",
        "The run stopped before reaching normal completion.",
        experiment="Review the worker, cancellation, or budget outcome in the run record.",
    ),
    "worker_interrupted": Symptom(
        "infrastructure",
        "An attempt ended before the worker could record its outcome.",
        experiment="Check the worker lease and recovery logs for the interrupted attempt.",
    ),
    "runtime_dependency_unavailable": Symptom(
        "infrastructure",
        "The worker reported an unavailable runtime dependency.",
        experiment="Check the worker environment and the configured provider adapter.",
    ),
    "unclassified_failure": Symptom(
        "grading",
        "The case failed without a more specific recorded classification.",
        experiment="Review the case details and the available attempt evidence.",
    ),
}


def attempt_symptom(attempt: AttemptRead) -> str:
    code = attempt.error.code if attempt.error else ""
    if code == "mock_fixture_missing":
        return "missing_fixture"
    if code in {"model_timeout", "http_target_timeout"}:
        return "target_timeout"
    if code in {"invalid_model_response", "invalid_http_response", "http_response_too_large"}:
        return "target_format"
    if code == "sdk_unavailable":
        return "runtime_dependency_unavailable"
    if code in {"worker_interrupted", "run_execution_error"}:
        return "worker_interrupted"
    return "target_unavailable"


def evidence_symptom(evaluator: str, code: str, status: str) -> str:
    missing = status == "insufficient_evidence"
    if evaluator == "safety.v1":
        return "safety_evidence_unavailable" if missing else "safety_policy_failure"
    if evaluator == "trajectory.v1":
        return "tool_evidence_unavailable" if missing else "tool_failure"
    if code in {"retrieval_unavailable", "ranking_unavailable", "retrieval_unlabeled"}:
        return "retrieval_unavailable"
    if code in {"retrieval_scored", "source_evidence_unavailable"}:
        return "retrieval_relevance"
    return "grading_failure" if missing else "grounding_failure"


def case_symptoms(case: CaseRead, run: RunDetail) -> list[tuple[str, FindingEvidence]]:
    observations: list[tuple[str, FindingEvidence]] = []
    required = required_output_graders(case, run.manifest)
    # Match exact_match: a blank or whitespace-only reference is a missing reference.
    has_reference = bool((case.case.expected.reference_answer or "").strip())
    if EXACT_MATCH in required and not has_reference:
        observations.append(
            (
                "missing_reference",
                FindingEvidence(case_id=case.case.id, check_id=EXACT_MATCH),
            )
        )
    for attempt in final_attempts(case):
        ref = FindingEvidence(case_id=case.case.id, repeat=attempt.repeat, attempt=attempt.number)
        if attempt.status == "error":
            observations.append((attempt_symptom(attempt), ref))
        for grade in attempt.grades or []:
            if grade.grader_version_id not in required:
                continue
            grade_ref = ref.model_copy(update={"check_id": grade.grader_version_id})
            if grade.status == "graded" and grade.passed is False:
                observations.append(("quality_mismatch", grade_ref))
            elif (
                grade.status != "graded"
                and (grade.grader_version_id != EXACT_MATCH or has_reference)
                and attempt.status == "succeeded"
            ):
                observations.append(("grading_failure", grade_ref))
        review = next(
            (
                item
                for item in case.evidence
                if (item.repeat, item.number) == (attempt.repeat, attempt.number)
            ),
            None,
        )
        if review is None:
            continue
        for assessment in review.grades:
            for finding in assessment.findings:
                if finding.status == "pass":
                    continue
                code = evidence_symptom(assessment.evaluator_id, finding.code, finding.status)
                located = ref.model_copy(
                    update={
                        "check_id": assessment.evaluator_id,
                        "trace_revision": review.trace_revision,
                    }
                )
                observations.extend(
                    (
                        code,
                        located.model_copy(
                            update={"event_id": item.event_id, "chunk_id": item.chunk_id}
                        ),
                    )
                    for item in finding.references
                )
                if not finding.references:
                    observations.append((code, located))
        if case.case.evidence and trace_required(case.case.evidence) and not review.complete:
            observations.append(
                (
                    "trace_unsealed",
                    ref.model_copy(update={"trace_revision": review.trace_revision}),
                )
            )
    return observations or [("unclassified_failure", FindingEvidence(case_id=case.case.id))]


def analyze_failures(run: RunDetail) -> list[FailureFinding]:
    grouped: dict[str, list[FindingEvidence]] = {}
    if run.status in {"failed", "cancelled", "budget_exhausted"}:
        grouped["run_interrupted"] = [FindingEvidence()]
    critical = {case.case.id for case in run.cases if case.case.severity == "critical"}
    for case in run.cases:
        if case.status in {"fail", "error"}:
            for code, reference in case_symptoms(case, run):
                references = grouped.setdefault(code, [])
                if reference not in references:
                    references.append(reference)

    findings = []
    for code, references in grouped.items():
        symptom = TAXONOMY[code]
        case_ids = sorted({ref.case_id for ref in references if ref.case_id is not None})
        findings.append(
            FailureFinding(
                code=code,
                category=symptom.category,
                observation=symptom.observation,
                severity="critical" if critical.intersection(case_ids) else "standard",
                affected_case_ids=case_ids,
                evidence=references,
                hypothesis=symptom.hypothesis,
                confidence=symptom.confidence,
                suggested_experiment=symptom.experiment,
            )
        )
    return sorted(
        findings,
        key=lambda item: (item.severity != "critical", -len(item.affected_case_ids), item.code),
    )

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Request
from sqlalchemy import func, select

from backend.app.accounting import ledger
from backend.app.accounting.schemas import CostTotals
from backend.app.api.evaluations import (
    ScopedProject,
    add_target_revision,
    dataset_snapshot,
    require_model,
    run_detail,
    stage_run,
    target_snapshot,
)
from backend.app.api.projects import Actor, Admin, Session
from backend.app.core.errors import ApiError
from backend.app.core.operations import audit_event, work_quota
from backend.app.db.models import (
    CalibrationSuite,
    Dataset,
    DatasetVersion,
    EvaluationRun,
    OptimizationStudy,
    Project,
    PromptCandidate,
    ProviderCall,
    RefinementJob,
    Target,
    TargetRevision,
)
from backend.app.evaluations.schemas import (
    CaseInput,
    PromptTrial,
    RunDetail,
    RunManifest,
    TargetRevisionCreate,
    TargetSnapshot,
)
from backend.app.refinement.budget import price_limit, require_budget, reserve_call, reserve_run
from backend.app.refinement.calibration import calibration_read, observation_totals
from backend.app.refinement.generation import OPTIMIZER_OUTPUT_TOKENS
from backend.app.refinement.schemas import (
    ApprovalRecord,
    ApprovalRequest,
    CalibrationCreate,
    CalibrationManifest,
    CalibrationObservation,
    CalibrationRead,
    FrozenStudy,
    RoundCreate,
    RoundManifest,
    SelectionRecord,
    SelectionRequest,
    SpendRead,
    StudyCreate,
    StudyRead,
    StudySummary,
    SuiteCreate,
    SuiteRead,
)
from backend.app.refinement.studies import (
    available_budget,
    comparison,
    held_out_index,
    require_reservation,
    spend_read,
    study_candidates,
    study_jobs,
    study_read,
    study_spend,
    summary,
    trial_manifest,
    validate_idle,
)

router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["refinement"])


@router.get("/calibration")
async def list_suites(project: ScopedProject, session: Session) -> list[SuiteRead]:
    rows = await session.scalars(
        select(CalibrationSuite)
        .where(CalibrationSuite.project_id == project.id)
        .order_by(CalibrationSuite.created_at.desc())
    )
    return [SuiteRead.model_validate(item, from_attributes=True) for item in rows]


@router.post("/calibration", status_code=201)
async def create_suite(payload: SuiteCreate, project: ScopedProject, session: Session) -> SuiteRead:
    row = CalibrationSuite(
        project_id=project.id,
        name=payload.name,
        examples=payload.model_dump(mode="json")["examples"],
    )
    session.add(row)
    await session.flush()
    audit_event(session, "calibration_suite.created", project.id, row.id)
    await session.commit()
    return SuiteRead.model_validate(row, from_attributes=True)


async def get_suite(session: Session, project_id: UUID, suite_id: UUID) -> CalibrationSuite:
    suite = await session.scalar(
        select(CalibrationSuite).where(
            CalibrationSuite.id == suite_id,
            CalibrationSuite.project_id == project_id,
        )
    )
    if suite is None:
        raise ApiError(404, "calibration_not_found", "Calibration suite not found.")
    return suite


async def calibration_spend(session: Session, job: RefinementJob) -> SpendRead:
    manifest = CalibrationManifest.model_validate(job.manifest)
    totals = await ledger.scope_totals(session, ProviderCall.refinement_job_id == job.id)
    if job.lease_token is None:
        # Jobs that ran before the provider-call ledger keep the costs their results recorded.
        observations = [CalibrationObservation.model_validate(item) for item in job.results]
        totals += observation_totals(observations)
    return spend_read(manifest.max_cost_usd, totals)


@router.get("/calibration/{suite_id}/jobs")
async def list_calibrations(
    suite_id: UUID,
    project: ScopedProject,
    session: Session,
) -> list[CalibrationRead]:
    suite = await get_suite(session, project.id, suite_id)
    jobs = await session.scalars(
        select(RefinementJob)
        .where(RefinementJob.suite_id == suite.id)
        .order_by(RefinementJob.created_at.desc())
        .limit(20)
    )
    return [calibration_read(suite, job, await calibration_spend(session, job)) for job in jobs]


@router.get("/calibration/{suite_id}/jobs/{job_id}")
async def get_calibration(
    suite_id: UUID,
    job_id: UUID,
    project: ScopedProject,
    session: Session,
) -> CalibrationRead:
    suite = await get_suite(session, project.id, suite_id)
    job = await session.scalar(
        select(RefinementJob).where(
            RefinementJob.suite_id == suite.id,
            RefinementJob.id == job_id,
        )
    )
    if job is None:
        raise ApiError(404, "calibration_job_not_found", "Calibration job not found.")
    return calibration_read(suite, job, await calibration_spend(session, job))


@router.post("/calibration/{suite_id}/jobs", status_code=202)
async def start_calibration(
    suite_id: UUID,
    payload: CalibrationCreate,
    project: ScopedProject,
    session: Session,
    request: Request,
    actor: Actor,
) -> CalibrationRead:
    suite = await get_suite(session, project.id, suite_id)
    model = require_model(payload.judge.model_id, request, actor, structured_output=True)
    limits = {model.id: price_limit(model)}
    calls = sum(2 if item["kind"] == "pair" else 1 for item in suite.examples)
    require_budget(reserve_call(model.id, limits, 1024) * calls, payload.max_cost_usd)
    manifest = CalibrationManifest(**payload.model_dump(), prices=limits)
    await work_quota(session, project.id)
    job = RefinementJob(suite_id=suite.id, manifest=manifest.model_dump(mode="json"))
    session.add(job)
    await session.flush()
    audit_event(session, "calibration.queued", project.id, job.id)
    await session.commit()
    return calibration_read(suite, job, spend_read(manifest.max_cost_usd, CostTotals()))


def input_signature(raw: object) -> tuple[tuple[str, str], ...]:
    return tuple(
        (message.role, " ".join(message.content.casefold().split()))
        for message in CaseInput.model_validate(raw).messages
    )


async def require_unused_holdout(
    session: Session,
    project_id: UUID,
    holdout: list[tuple[str, str, dict[str, object]]],
) -> None:
    requested = {input_signature(messages) for _, _, messages in holdout}
    used = await held_out_index(session, project_id)
    if any(input_signature(messages) in requested for _, _, messages in used):
        raise ApiError(
            409,
            "held_out_already_used",
            "Use held-out inputs that have not been evaluated in this project.",
        )


@router.get("/optimization")
async def list_studies(project: ScopedProject, session: Session) -> list[StudySummary]:
    rows = await session.scalars(
        select(OptimizationStudy)
        .where(OptimizationStudy.project_id == project.id)
        .order_by(OptimizationStudy.created_at.desc())
    )
    return [summary(row) for row in rows]


@router.post("/optimization", status_code=201)
async def create_study(
    payload: StudyCreate,
    project: ScopedProject,
    session: Session,
    request: Request,
    actor: Actor,
) -> StudyRead:
    baseline = await session.scalar(
        select(EvaluationRun).where(
            EvaluationRun.project_id == project.id,
            EvaluationRun.id == payload.development_run_id,
        )
    )
    if baseline is None:
        raise ApiError(
            404, "development_run_not_found", "Development run not found in this project."
        )
    manifest = RunManifest.model_validate(baseline.manifest)
    if (
        baseline.status != "completed"
        or manifest.prompt_trial is not None
        or manifest.target.model_id is None
    ):
        raise ApiError(
            422, "development_run_required", "Choose a completed direct-model development baseline."
        )
    development = await session.get_one(DatasetVersion, baseline.dataset_version_id)
    if any(case.get("split", "development") != "development" for case in development.cases):
        raise ApiError(
            422,
            "development_split_required",
            "The baseline dataset must contain development cases only.",
        )
    held_out = await held_out_index(session, project.id, payload.held_out_version_id)
    if not held_out:
        raise ApiError(
            404, "held_out_version_not_found", "Held-out dataset version not found in this project."
        )
    if any(split != "held_out" for _, split, _ in held_out):
        raise ApiError(
            422,
            "held_out_split_required",
            "Every case in the held-out version must be labeled held_out.",
        )
    dev_ids = {case["id"] for case in development.cases}
    dev_inputs = {input_signature(case["input"]) for case in development.cases}
    if any(
        identifier in dev_ids or input_signature(messages) in dev_inputs
        for identifier, _, messages in held_out
    ):
        raise ApiError(
            422,
            "dataset_split_overlap",
            "Development and held-out versions must have distinct case IDs and inputs.",
        )
    await require_unused_holdout(session, project.id, held_out)

    recorded = await run_detail(baseline, session)
    failures = {case.case.id: case for case in recorded.cases if case.status in {"fail", "error"}}
    requested = set(payload.failure_case_ids)
    if not requested <= failures.keys() or len(requested) != len(payload.failure_case_ids):
        raise ApiError(
            422,
            "development_failures_required",
            "Select distinct failed cases from the development baseline.",
        )
    source = []
    for case_id in payload.failure_case_ids:
        result = failures[case_id]
        source.append(
            {
                "case_id": case_id,
                "status": result.status,
                "messages": [
                    {"role": item.role, "content": item.content[:1000]}
                    for item in result.case.input.messages[:6]
                ],
                "expected": {
                    "reference_answer": (result.case.expected.reference_answer or "")[:1000],
                    "behavior": result.case.expected.behavior[:4],
                },
                "observed_output": (result.attempt.output or "")[:1000] if result.attempt else "",
            }
        )
    models = [
        require_model(payload.optimizer_model_id, request, actor, structured_output=True),
        require_model(manifest.target.model_id, request, actor),
    ]
    if manifest.judge is not None:
        models.append(
            require_model(manifest.judge.model_id, request, actor, structured_output=True)
        )
    options = FrozenStudy(
        **payload.model_dump(), prices={model.id: price_limit(model) for model in models}
    )
    require_budget(
        reserve_call(payload.optimizer_model_id, options.prices, OPTIMIZER_OUTPUT_TOKENS),
        options.max_cost_usd,
    )
    study = OptimizationStudy(
        project_id=project.id,
        development_run_id=baseline.id,
        held_out_version_id=payload.held_out_version_id,
        options=options.model_dump(mode="json"),
        source=source,
    )
    session.add(study)
    await session.flush()
    audit_event(session, "optimization.created", project.id, study.id)
    await session.commit()
    return study_read(study, manifest, [], [], {}, await study_spend(session, study))


async def get_study(
    session: Session, project_id: UUID, study_id: UUID, *, lock: bool = False
) -> OptimizationStudy:
    query = select(OptimizationStudy).where(
        OptimizationStudy.id == study_id,
        OptimizationStudy.project_id == project_id,
    )
    if lock:
        query = query.with_for_update()
    study = await session.scalar(query)
    if study is None:
        raise ApiError(404, "study_not_found", "Prompt optimization study not found.")
    return study


async def baseline_manifest(session: Session, study: OptimizationStudy) -> RunManifest:
    return RunManifest.model_validate(
        (await session.get_one(EvaluationRun, study.development_run_id)).manifest
    )


async def trial_runs(
    session: Session,
    study: OptimizationStudy,
    candidates: list[PromptCandidate],
    *,
    include_held_out: bool = False,
) -> dict[UUID, RunDetail]:
    ids = [item.development_run_id for item in candidates if item.development_run_id is not None]
    if include_held_out and study.selection is not None:
        ids.extend(
            item
            for item in (study.held_out_baseline_id, study.held_out_candidate_id)
            if item is not None
        )
    return {
        item: await run_detail(await session.get_one(EvaluationRun, item), session) for item in ids
    }


async def view_study(session: Session, study: OptimizationStudy) -> StudyRead:
    candidates = await study_candidates(session, study.id)
    return study_read(
        study,
        await baseline_manifest(session, study),
        await study_jobs(session, study.id),
        candidates,
        await trial_runs(session, study, candidates, include_held_out=True),
        await study_spend(session, study),
    )


@router.get("/optimization/{study_id}")
async def read_study(study_id: UUID, project: ScopedProject, session: Session) -> StudyRead:
    return await view_study(session, await get_study(session, project.id, study_id))


def require_unselected(study: OptimizationStudy) -> None:
    if study.selection is not None:
        raise ApiError(409, "candidate_frozen", "Candidate selection is frozen for this study.")


@router.post("/optimization/{study_id}/rounds", status_code=202)
async def start_round(
    study_id: UUID,
    payload: RoundCreate,
    project: ScopedProject,
    session: Session,
) -> StudyRead:
    study = await get_study(session, project.id, study_id, lock=True)
    require_unselected(study)
    config = FrozenStudy.model_validate(study.options)
    jobs = await study_jobs(session, study.id)
    candidates = await study_candidates(session, study.id)
    trials = await trial_runs(session, study, candidates)
    spend = await study_spend(session, study)
    validate_idle(jobs, list(trials.values()), spend)
    if len(jobs) >= config.max_rounds or len(candidates) + payload.count > config.max_candidates:
        raise ApiError(
            409,
            "study_iteration_limit",
            "This round would exceed the study's iteration or candidate limit.",
        )
    require_budget(
        reserve_call(config.optimizer_model_id, config.prices, OPTIMIZER_OUTPUT_TOKENS),
        available_budget(spend),
    )
    manifest = RoundManifest(
        count=payload.count, optimizer_model_id=config.optimizer_model_id, prices=config.prices
    )
    await work_quota(session, project.id)
    job = RefinementJob(study_id=study.id, manifest=manifest.model_dump(mode="json"))
    session.add(job)
    await session.flush()
    audit_event(session, "optimization.round_queued", project.id, job.id)
    await session.commit()
    return await view_study(session, study)


def require_candidate(candidates: list[PromptCandidate], candidate_id: UUID) -> PromptCandidate:
    candidate = next((item for item in candidates if item.id == candidate_id), None)
    if candidate is None:
        raise ApiError(404, "candidate_not_found", "Prompt candidate not found in this study.")
    return candidate


@router.post("/optimization/{study_id}/candidates/{candidate_id}/evaluate", status_code=202)
async def evaluate_candidate(
    study_id: UUID,
    candidate_id: UUID,
    project: ScopedProject,
    session: Session,
) -> StudyRead:
    study = await get_study(session, project.id, study_id, lock=True)
    require_unselected(study)
    candidates = await study_candidates(session, study.id)
    candidate = require_candidate(candidates, candidate_id)
    if candidate.development_run_id is not None:
        return await view_study(session, study)
    config = FrozenStudy.model_validate(study.options)
    jobs = await study_jobs(session, study.id)
    trials = await trial_runs(session, study, candidates)
    spend = await study_spend(session, study)
    validate_idle(jobs, list(trials.values()), spend)
    baseline = await baseline_manifest(session, study)
    dataset = await session.get_one(DatasetVersion, baseline.dataset.version_id)
    reserved = reserve_run(baseline, config.prices, dataset.case_count)
    require_reservation([reserved], spend)
    await work_quota(session, project.id)
    manifest = trial_manifest(
        baseline,
        PromptTrial(
            study_id=study.id,
            stage="development",
            candidate_id=candidate.id,
            system_prompt=candidate.prompt,
        ),
        reserved,
        config,
    )
    candidate.development_run_id = (await stage_run(session, project.id, manifest, dataset)).id
    await session.commit()
    return await view_study(session, study)


@router.post("/optimization/{study_id}/select")
async def select_candidate(
    study_id: UUID,
    payload: SelectionRequest,
    project: ScopedProject,
    session: Session,
) -> StudyRead:
    study = await get_study(session, project.id, study_id, lock=True)
    require_unselected(study)
    candidates = await study_candidates(session, study.id)
    candidate = require_candidate(candidates, payload.candidate_id)
    jobs = await study_jobs(session, study.id)
    trials = await trial_runs(session, study, candidates)
    validate_idle(jobs, list(trials.values()), await study_spend(session, study))
    evaluated = trials.get(candidate.development_run_id) if candidate.development_run_id else None
    if (
        evaluated is None
        or evaluated.status != "completed"
        or evaluated.result.fully_graded_repeats != evaluated.result.planned_repeats
    ):
        raise ApiError(
            409,
            "candidate_requires_development",
            "Choose a completed candidate with full development grading coverage.",
        )
    baseline = await run_detail(
        await session.get_one(EvaluationRun, study.development_run_id), session
    )
    study.selection = SelectionRecord(
        **payload.model_dump(),
        development=comparison(evaluated, baseline),
        source_case_ids=candidate.source_case_ids,
        selected_at=datetime.now(UTC),
    ).model_dump(mode="json")
    audit_event(session, "optimization.selected", project.id, candidate.id)
    await session.commit()
    return await view_study(session, study)


@router.post("/optimization/{study_id}/held-out", status_code=202)
async def evaluate_held_out(study_id: UUID, project: ScopedProject, session: Session) -> StudyRead:
    study = await get_study(session, project.id, study_id, lock=True)
    if study.selection is None:
        raise ApiError(
            409,
            "candidate_selection_required",
            "Freeze the selected candidate before evaluating held-out data.",
        )
    if study.held_out_baseline_id is not None:
        return await view_study(session, study)
    selection = SelectionRecord.model_validate(study.selection)
    candidates = await study_candidates(session, study.id)
    candidate = require_candidate(candidates, selection.candidate_id)
    config = FrozenStudy.model_validate(study.options)
    jobs = await study_jobs(session, study.id)
    trials = await trial_runs(session, study, candidates)
    spend = await study_spend(session, study)
    validate_idle(jobs, list(trials.values()), spend)

    # Serialize held-out queues even when they refer to different versions of the same inputs.
    await session.execute(
        select(Project.id).where(Project.id == project.id).with_for_update(key_share=True)
    )
    await require_unused_holdout(
        session, project.id, await held_out_index(session, project.id, study.held_out_version_id)
    )
    dataset = await session.get_one(DatasetVersion, study.held_out_version_id)
    owner = await session.get_one(Dataset, dataset.dataset_id)
    baseline = (await baseline_manifest(session, study)).model_copy(
        update={"dataset": dataset_snapshot(owner, dataset)}
    )
    reserved = reserve_run(baseline, config.prices, dataset.case_count)
    require_reservation([reserved, reserved], spend)
    await work_quota(session, project.id, slots=2)
    original = trial_manifest(
        baseline,
        PromptTrial(
            study_id=study.id, stage="held_out", system_prompt=baseline.target.system_prompt
        ),
        reserved,
        config,
    )
    anchor = await stage_run(session, project.id, original, dataset)
    proposed = trial_manifest(
        baseline,
        PromptTrial(
            study_id=study.id,
            stage="held_out",
            candidate_id=candidate.id,
            system_prompt=candidate.prompt,
        ),
        reserved,
        config,
    ).model_copy(update={"baseline_run_id": anchor.id})
    study.held_out_baseline_id = anchor.id
    study.held_out_candidate_id = (await stage_run(session, project.id, proposed, dataset)).id
    await session.commit()
    return await view_study(session, study)


@router.post("/optimization/{study_id}/approve")
async def approve_candidate(
    study_id: UUID,
    payload: ApprovalRequest,
    project: ScopedProject,
    session: Session,
    admin: Admin,
) -> StudyRead:
    study = await get_study(session, project.id, study_id, lock=True)
    if study.approval is not None:
        return await view_study(session, study)
    view = await view_study(session, study)
    compared = view.held_out_comparison
    if (
        compared is None
        or view.selection is None
        or compared.candidate.verdict != "pass"
        or compared.baseline.fully_graded_repeats != compared.baseline.planned_repeats
    ):
        raise ApiError(
            409,
            "passing_holdout_required",
            "Approval requires a completed held-out comparison and a passing candidate.",
        )
    committed = (
        view.spend.known_cost_usd + view.spend.reserved_cost_usd + view.spend.unsettled_cost_usd
    )
    if view.spend.cost_unavailable or committed > view.max_cost_usd:
        raise ApiError(
            409,
            "study_budget_unverified",
            "Approval requires the study to finish within its measured cost limit.",
        )
    study.approval = ApprovalRecord(
        **payload.model_dump(),
        candidate_id=view.selection.candidate_id,
        held_out=compared,
        approved_at=datetime.now(UTC),
    ).model_dump(mode="json")
    audit_event(session, "optimization.approved", project.id, study.id)
    await session.commit()
    return await view_study(session, study)


@router.post("/optimization/{study_id}/promote", status_code=201)
async def promote_candidate(
    study_id: UUID, project: ScopedProject, session: Session, admin: Admin
) -> TargetSnapshot:
    study = await get_study(session, project.id, study_id, lock=True)
    if study.approval is None:
        raise ApiError(
            409,
            "human_approval_required",
            "Approve the held-out comparison before promoting the prompt.",
        )
    original = (await baseline_manifest(session, study)).target
    target = await session.get_one(Target, original.target_id, with_for_update=True)
    if study.promoted_revision_id is not None:
        return target_snapshot(
            target, await session.get_one(TargetRevision, study.promoted_revision_id)
        )
    latest = await session.scalar(
        select(func.max(TargetRevision.version)).where(TargetRevision.target_id == target.id)
    )
    if latest != original.version:
        raise ApiError(
            409,
            "target_revision_changed",
            "The target has a newer revision. Review the prompt against a fresh baseline.",
        )
    approved = ApprovalRecord.model_validate(study.approval)
    candidate = require_candidate(await study_candidates(session, study.id), approved.candidate_id)
    revision = await add_target_revision(
        session,
        target.id,
        TargetRevisionCreate(
            model_id=original.model_id,
            system_prompt=candidate.prompt,
            constraints=original.constraints,
        ),
        None,
    )
    study.promoted_revision_id = revision.id
    audit_event(session, "optimization.promoted", project.id, revision.id)
    await session.commit()
    return target_snapshot(target, revision)

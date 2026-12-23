from collections.abc import Coroutine
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import func, select

from backend.app.accounting import ledger
from backend.app.accounting.ledger import Meter, Owner, metering
from backend.app.api.projects import Actor, Session, get_project
from backend.app.core.config import ModelPricing, Settings
from backend.app.core.errors import ApiError
from backend.app.core.operations import audit_event, reserve_draft_call, work_quota
from backend.app.db.models import (
    CaseAttempt,
    Dataset,
    DatasetVersion,
    EvaluationRun,
    Project,
    ProviderCall,
    RunCase,
    Target,
    TargetRevision,
)
from backend.app.evaluations.authoring import (
    DatasetDraft,
    DatasetDraftRequest,
    DatasetReview,
    EvaluationPlanDraft,
    PlanRequest,
    ValidationRequest,
    generate_cases,
    plan_draft,
    validate_cases,
)
from backend.app.evaluations.evidence import with_evidence
from backend.app.evaluations.http_target import approved_endpoint
from backend.app.evaluations.results import (
    compare_results,
    compatibility_issues,
    release_result,
    run_metrics,
)
from backend.app.evaluations.runner import finish_run
from backend.app.evaluations.schemas import (
    RUBRIC_JUDGE,
    TERMINAL_RUNS,
    AttemptRead,
    CaseRead,
    DatasetCase,
    DatasetCreate,
    DatasetImport,
    DatasetSnapshot,
    DatasetSplit,
    EvaluationCatalog,
    HttpTargetConfig,
    RunComparison,
    RunCreate,
    RunDetail,
    RunManifest,
    RunRead,
    TargetCreate,
    TargetRevisionCreate,
    TargetSnapshot,
    parse_dataset,
)
from backend.app.evidence.service import run_traces
from backend.app.gateway.base import ModelRequest
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.gateway.routing import AvailableModel, available_models

router = APIRouter(prefix="/api/v1", tags=["evaluations"])
ScopedProject = Annotated[Project, Depends(get_project)]


def require_model(
    model_id: str, request: Request, actor: Actor, *, structured_output: bool = False
) -> AvailableModel:
    models = available_models(request.app.state.settings, actor.organization_id)
    model = next((option for option in models if option.id == model_id), None)
    if model is None:
        raise ApiError(422, "unknown_model", "Select a model configured for this organization.")
    if structured_output and not model.supports_structured_output:
        raise ApiError(
            422, "unsupported_judge_model", "Select a judge that supports structured output."
        )
    return model


def freeze_http_target(
    payload: TargetRevisionCreate, request: Request, actor: Actor
) -> HttpTargetConfig | None:
    if payload.model_id is not None:
        require_model(payload.model_id, request, actor)
        return None
    assert payload.http is not None
    settings: Settings = request.app.state.settings
    endpoint = settings.http_target_endpoints.get(actor.organization_id, {}).get(
        payload.http.endpoint_id
    )
    if endpoint is None:
        raise ApiError(
            422, "unknown_http_endpoint", "Select an approved HTTP endpoint for this organization."
        )
    return HttpTargetConfig(
        **payload.http.model_dump(),
        url=endpoint.url,
        supports_idempotency=endpoint.supports_idempotency,
    )


def require_approved_endpoint(
    target: HttpTargetConfig, request: Request, actor: Actor, *, retries: bool = False
) -> None:
    endpoint = approved_endpoint(request.app.state.settings, actor.organization_id, target)
    if endpoint is None:
        raise ApiError(
            422, "http_endpoint_unavailable", "The frozen HTTP endpoint is no longer approved."
        )
    if retries and not (target.supports_idempotency and endpoint.supports_idempotency):
        raise ApiError(
            422,
            "http_retries_unavailable",
            "HTTP retries require an endpoint that supports idempotency keys.",
        )


def target_snapshot(target: Target, revision: TargetRevision) -> TargetSnapshot:
    return TargetSnapshot(
        target_id=target.id,
        revision_id=revision.id,
        name=target.name,
        version=revision.version,
        model_id=revision.model_id,
        http=HttpTargetConfig.model_validate(revision.http_config)
        if revision.http_config
        else None,
        system_prompt=revision.system_prompt,
        constraints=revision.constraints,
    )


def dataset_snapshot(dataset: Dataset, version: DatasetVersion) -> DatasetSnapshot:
    splits: set[DatasetSplit] = {case.get("split", "development") for case in version.cases}
    return DatasetSnapshot(
        dataset_id=dataset.id,
        version_id=version.id,
        name=dataset.name,
        version=version.version,
        case_count=version.case_count,
        splits=sorted(splits),
    )


@router.get("/projects/{project_id}/evaluation")
async def catalog(
    project: ScopedProject, session: Session, request: Request, actor: Actor
) -> EvaluationCatalog:
    targets = await session.execute(
        select(Target, TargetRevision)
        .join(TargetRevision)
        .where(Target.project_id == project.id)
        .order_by(Target.name, Target.id, TargetRevision.version.desc())
    )
    datasets = await session.execute(
        select(Dataset, DatasetVersion)
        .join(DatasetVersion)
        .where(Dataset.project_id == project.id)
        .order_by(Dataset.name, Dataset.id, DatasetVersion.version.desc())
    )
    runs = await session.scalars(
        select(EvaluationRun)
        .where(EvaluationRun.project_id == project.id)
        .order_by(EvaluationRun.created_at.desc(), EvaluationRun.id)
        .limit(30)
    )
    settings: Settings = request.app.state.settings
    models = available_models(settings, actor.organization_id)
    return EvaluationCatalog(
        model_ids=[model.id for model in models],
        models=models,
        http_endpoint_ids=sorted(settings.http_target_endpoints.get(actor.organization_id, {})),
        targets=[target_snapshot(target, revision) for target, revision in targets],
        datasets=[dataset_snapshot(dataset, version) for dataset, version in datasets],
        runs=[RunRead.model_validate(run) for run in runs],
    )


@router.post("/projects/{project_id}/targets", status_code=201)
async def create_target(
    payload: TargetCreate, project: ScopedProject, session: Session, request: Request, actor: Actor
) -> TargetSnapshot:
    http = freeze_http_target(payload, request, actor)
    target = Target(project_id=project.id, name=payload.name)
    session.add(target)
    await session.flush()
    revision = TargetRevision(
        target_id=target.id,
        version=1,
        model_id=payload.model_id,
        http_config=http.model_dump(mode="json") if http is not None else None,
        system_prompt=payload.system_prompt,
        constraints=payload.constraints,
    )
    session.add(revision)
    await session.flush()
    audit_event(session, "target.created", project.id, revision.id)
    await session.commit()
    return target_snapshot(target, revision)


@router.post("/targets/{target_id}/revisions", status_code=201)
async def revise_target(
    target_id: UUID, payload: TargetRevisionCreate, session: Session, request: Request, actor: Actor
) -> TargetSnapshot:
    target = await session.scalar(
        select(Target)
        .join(Project)
        .where(Target.id == target_id, Project.organization_id == actor.organization_id)
        .with_for_update(of=Project, read=True, key_share=True)
    )
    if target is None:
        raise ApiError(404, "target_not_found", "Target not found.")
    await session.execute(select(Target.id).where(Target.id == target.id).with_for_update())
    http = freeze_http_target(payload, request, actor)
    revision = await add_target_revision(session, target.id, payload, http)
    audit_event(session, "target.revised", target.project_id, revision.id)
    await session.commit()
    return target_snapshot(target, revision)


async def add_target_revision(
    session: Session, target_id: UUID, payload: TargetRevisionCreate, http: HttpTargetConfig | None
) -> TargetRevision:
    previous = await session.scalar(
        select(func.max(TargetRevision.version)).where(TargetRevision.target_id == target_id)
    )
    revision = TargetRevision(
        target_id=target_id,
        version=(previous or 0) + 1,
        model_id=payload.model_id,
        http_config=http.model_dump(mode="json") if http is not None else None,
        system_prompt=payload.system_prompt,
        constraints=payload.constraints,
    )
    session.add(revision)
    await session.flush()
    return revision


async def save_dataset_version(
    session: Session, dataset: Dataset, version_number: int, cases: list[DatasetCase]
) -> DatasetSnapshot:
    version = DatasetVersion(
        dataset_id=dataset.id,
        version=version_number,
        case_count=len(cases),
        cases=[case.model_dump(mode="json") for case in cases],
    )
    session.add(version)
    await session.flush()
    audit_event(session, "dataset.imported", dataset.project_id, version.id)
    await session.commit()
    return dataset_snapshot(dataset, version)


@router.post("/projects/{project_id}/datasets", status_code=201)
async def create_dataset(
    payload: DatasetCreate, project: ScopedProject, session: Session
) -> DatasetSnapshot:
    cases = parse_dataset(payload.jsonl)
    dataset = Dataset(project_id=project.id, name=payload.name)
    session.add(dataset)
    await session.flush()
    return await save_dataset_version(session, dataset, 1, cases)


@router.post("/datasets/{dataset_id}/versions", status_code=201)
async def import_dataset_version(
    dataset_id: UUID, payload: DatasetImport, session: Session, actor: Actor
) -> DatasetSnapshot:
    dataset = await session.scalar(
        select(Dataset)
        .join(Project)
        .where(Dataset.id == dataset_id, Project.organization_id == actor.organization_id)
        .with_for_update(of=Project, read=True, key_share=True)
    )
    if dataset is None:
        raise ApiError(404, "dataset_not_found", "Dataset not found.")
    await session.execute(select(Dataset.id).where(Dataset.id == dataset.id).with_for_update())
    cases = parse_dataset(payload.jsonl)
    previous = await session.scalar(
        select(func.max(DatasetVersion.version)).where(DatasetVersion.dataset_id == dataset.id)
    )
    return await save_dataset_version(session, dataset, (previous or 0) + 1, cases)


async def stage_run(
    session: Session,
    project_id: UUID,
    manifest: RunManifest,
    dataset: DatasetVersion,
    rerun_of_id: UUID | None = None,
) -> EvaluationRun:
    run = EvaluationRun(
        project_id=project_id,
        target_revision_id=manifest.target.revision_id,
        dataset_version_id=dataset.id,
        rerun_of_id=rerun_of_id,
        manifest=manifest.model_dump(mode="json"),
    )
    session.add(run)
    await session.flush()
    session.add_all([RunCase(run_id=run.id, case_id=case["id"]) for case in dataset.cases])
    audit_event(session, "run.queued", project_id, run.id)
    return run


async def save_run(
    session: Session,
    project_id: UUID,
    manifest: RunManifest,
    dataset: DatasetVersion,
    rerun_of_id: UUID | None = None,
) -> RunRead:
    await work_quota(session, project_id)
    run = await stage_run(session, project_id, manifest, dataset, rerun_of_id)
    await session.commit()
    return RunRead.model_validate(run)


@router.post("/projects/{project_id}/runs", status_code=202)
async def create_run(
    payload: RunCreate, project: ScopedProject, session: Session, request: Request, actor: Actor
) -> RunRead:
    target = (
        await session.execute(
            select(Target, TargetRevision)
            .join(TargetRevision)
            .where(Target.project_id == project.id, TargetRevision.id == payload.target_revision_id)
        )
    ).one_or_none()
    if target is None:
        raise ApiError(404, "target_revision_not_found", "Target revision not found.")
    dataset = (
        await session.execute(
            select(Dataset, DatasetVersion)
            .join(DatasetVersion)
            .where(
                Dataset.project_id == project.id, DatasetVersion.id == payload.dataset_version_id
            )
        )
    ).one_or_none()
    if dataset is None:
        raise ApiError(404, "dataset_version_not_found", "Dataset version not found.")
    target_config = target_snapshot(*target)
    data = dataset_snapshot(*dataset)
    if "held_out" in data.splits:
        raise ApiError(
            422, "held_out_reserved", "Use a frozen optimization study to evaluate held-out cases."
        )
    priced_models: list[AvailableModel] = []
    if target_config.http is not None:
        require_approved_endpoint(
            target_config.http, request, actor, retries=payload.execution.max_attempts > 1
        )
    elif target_config.model_id is not None:
        priced_models.append(require_model(target_config.model_id, request, actor))
    if payload.judge is not None:
        priced_models.append(
            require_model(payload.judge.model_id, request, actor, structured_output=True)
        )
    prices: dict[str, ModelPricing] = {
        model.id: model.pricing for model in priced_models if model.pricing
    }
    if payload.budget.max_cost_usd is not None and (
        target_config.http is not None
        or any(model.id not in prices and model.id != MOCK_MODEL for model in priced_models)
    ):
        raise ApiError(
            422,
            "budget_pricing_unavailable",
            "Cost limits require pricing for every model. Use a time limit for HTTP targets.",
        )
    manifest = RunManifest(
        target=target_config,
        dataset=data,
        judge=payload.judge,
        judge_grader=RUBRIC_JUDGE if payload.judge else None,
        execution=payload.execution,
        budget=payload.budget,
        release=payload.release,
        baseline_run_id=payload.baseline_run_id,
        model_prices=prices,
    )
    if payload.baseline_run_id is not None:
        await compatible_baseline(session, project.id, manifest, payload.baseline_run_id)
    return await save_run(session, project.id, manifest, dataset[1])


async def scoped_run(run_id: UUID, session: Session, actor: Actor) -> EvaluationRun:
    run = await session.scalar(
        select(EvaluationRun)
        .join(Project)
        .where(EvaluationRun.id == run_id, Project.organization_id == actor.organization_id)
        .with_for_update(of=Project, read=True, key_share=True)
    )
    if run is None:
        raise ApiError(404, "run_not_found", "Run not found.")
    return run


ScopedRun = Annotated[EvaluationRun, Depends(scoped_run)]


async def run_detail(run: EvaluationRun, session: Session) -> RunDetail:
    summary = RunRead.model_validate(run)
    dataset = await session.get_one(DatasetVersion, run.dataset_version_id)
    rows = await session.scalars(select(RunCase).where(RunCase.run_id == run.id))
    by_id = {row.case_id: row for row in rows}
    attempts_by_case: dict[str, list[AttemptRead]] = {}
    attempts = await session.scalars(
        select(CaseAttempt)
        .where(CaseAttempt.run_id == run.id)
        .order_by(CaseAttempt.repeat, CaseAttempt.number)
    )
    for attempt in attempts:
        attempts_by_case.setdefault(attempt.case_id, []).append(AttemptRead.model_validate(attempt))
    traces_by_attempt = await run_traces(session, run.id)
    cases = []
    for raw_case in dataset.cases:
        case = DatasetCase.model_validate(raw_case)
        result = by_id[case.id]
        history = attempts_by_case.get(case.id, [])
        cases.append(
            with_evidence(
                CaseRead(
                    case=case,
                    status=result.status,
                    grades=result.grades,
                    attempt=next(
                        (attempt for attempt in reversed(history) if attempt.repeat == 1), None
                    ),
                    attempts=history,
                ),
                summary.manifest,
                traces_by_attempt,
            )
        )
    return RunDetail(
        **summary.model_dump(),
        cases=cases,
        result=release_result(summary, cases),
        metrics=run_metrics(
            summary,
            cases,
            list(await session.scalars(select(ProviderCall).where(ProviderCall.run_id == run.id))),
        ),
    )


@router.get("/runs/{run_id}")
async def read_run(run: ScopedRun, session: Session) -> RunDetail:
    return await run_detail(run, session)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run: ScopedRun, session: Session) -> RunRead:
    current = await session.get_one(
        EvaluationRun, run.id, with_for_update=True, populate_existing=True
    )
    if current.status in {"queued", "running"}:
        audit_event(session, "run.cancel_requested", run.project_id, run.id)
    if current.status == "queued":
        await finish_run(session, current, "cancelled")
    elif current.status == "running":
        current.status = "cancelling"
    elif current.status in TERMINAL_RUNS and current.status != "cancelled":
        raise ApiError(409, "terminal_run", "The run has already finished.")
    await session.commit()
    return RunRead.model_validate(current)


async def compatible_baseline(
    session: Session, project_id: UUID, manifest: RunManifest, baseline_id: UUID
) -> EvaluationRun:
    baseline = await session.scalar(
        select(EvaluationRun).where(
            EvaluationRun.id == baseline_id, EvaluationRun.project_id == project_id
        )
    )
    if baseline is None:
        raise ApiError(404, "baseline_not_found", "Baseline run not found in this project.")
    if baseline.status != "completed":
        raise ApiError(409, "incomplete_baseline", "The baseline must be a completed run.")
    issues = compatibility_issues(manifest, RunManifest.model_validate(baseline.manifest))
    if issues:
        raise ApiError(422, "incompatible_baseline", " ".join(issues))
    return baseline


@router.get("/runs/{run_id}/comparison")
async def compare_run(
    run: ScopedRun, session: Session, baseline_run_id: UUID | None = None
) -> RunComparison:
    manifest = RunManifest.model_validate(run.manifest)
    baseline_id = baseline_run_id or manifest.baseline_run_id
    if baseline_id is None or baseline_id == run.id:
        raise ApiError(
            422, "baseline_required", "Choose a different completed run as the baseline."
        )
    if run.status != "completed":
        raise ApiError(409, "incomplete_candidate", "The candidate must be a completed run.")
    baseline = await compatible_baseline(session, run.project_id, manifest, baseline_id)
    current = await run_detail(run, session)
    prior = await run_detail(baseline, session)
    return compare_results(current, prior)


@router.get("/runs/{run_id}/export")
async def export_run(run: ScopedRun, session: Session) -> Response:
    detail = await run_detail(run, session)
    return Response(
        detail.model_dump_json(),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="evalforge-{run.id}.json"'},
    )


@router.post("/runs/{run_id}/rerun", status_code=202)
async def rerun(
    run: ScopedRun,
    session: Session,
    request: Request,
    actor: Actor,
) -> RunRead:
    manifest = RunManifest.model_validate(run.manifest)
    if manifest.prompt_trial is not None:
        raise ApiError(
            409,
            "prompt_trial_reserved",
            "Prompt trials follow the study's frozen workflow and budget.",
        )
    if manifest.target.http is not None:
        require_approved_endpoint(
            manifest.target.http, request, actor, retries=manifest.execution.max_attempts > 1
        )
    dataset = await session.get_one(DatasetVersion, run.dataset_version_id)
    return await save_run(session, run.project_id, manifest, dataset, run.id)


class DraftMeter(Meter):
    """Records authoring calls. No run or study budget covers them; the draft quota limits them."""

    def __init__(self, session: Session, project: Project, model: AvailableModel) -> None:
        super().__init__()
        self.session = session
        self.project = project
        self.model = model
        self.token = uuid4()

    async def open(self, request: ModelRequest) -> UUID:
        plan = ledger.model_plan(request, self.model.pricing, self.model.max_context_tokens)
        owner = Owner(
            organization_id=self.project.organization_id,
            project_id=self.project.id,
            purpose="draft",
        )
        call_id = await ledger.reserve(self.session, f"draft:{uuid4()}", owner, plan, self.token)
        await ledger.mark_dispatched(self.session, call_id, self.token, request.timeout_seconds)
        # The row is durable before the request leaves.
        await self.session.commit()
        return call_id


async def metered_draft[T](
    session: Session, project: Project, model: AvailableModel, work: Coroutine[Any, Any, T]
) -> T:
    meter = DraftMeter(session, project, model)
    try:
        with metering(meter):
            return await work
    finally:
        if meter.pending:
            await meter.settle_pending(session, meter.token)
            await session.commit()


@router.post("/projects/{project_id}/drafts/plan")
async def draft_plan(
    payload: PlanRequest,
    project: ScopedProject,
    session: Session,
    request: Request,
    actor: Actor,
) -> EvaluationPlanDraft:
    revision = await session.scalar(
        select(TargetRevision)
        .join(Target)
        .where(
            Target.project_id == project.id,
            TargetRevision.id == payload.target_revision_id,
        )
    )
    if revision is None:
        raise ApiError(404, "target_revision_not_found", "Target revision not found.")
    model = require_model(payload.model_id, request, actor, structured_output=True)
    await reserve_draft_call(session, project)
    return await metered_draft(
        session,
        project,
        model,
        plan_draft(
            request.app.state.settings,
            actor.organization_id,
            payload,
            "http" if revision.http_config else "model",
        ),
    )


@router.post("/projects/{project_id}/drafts/cases")
async def draft_cases(
    payload: DatasetDraftRequest,
    project: ScopedProject,
    session: Session,
    request: Request,
    actor: Actor,
) -> DatasetDraft:
    model = require_model(payload.model_id, request, actor, structured_output=True)
    await reserve_draft_call(session, project)
    settings = request.app.state.settings
    return await metered_draft(
        session, project, model, generate_cases(settings, actor.organization_id, payload)
    )


@router.post("/projects/{project_id}/drafts/review")
async def review_cases(
    payload: ValidationRequest,
    project: ScopedProject,
    session: Session,
    request: Request,
    actor: Actor,
) -> DatasetReview:
    model = require_model(payload.model_id, request, actor, structured_output=True)
    await reserve_draft_call(session, project)
    settings = request.app.state.settings
    return await metered_draft(
        session, project, model, validate_cases(settings, actor.organization_id, payload)
    )

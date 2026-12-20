from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy import and_, func, select

from backend.app.api.projects import Actor, Session, get_project
from backend.app.core.config import Settings
from backend.app.core.errors import ApiError
from backend.app.db.models import (
    CaseAttempt,
    Dataset,
    DatasetVersion,
    EvaluationRun,
    Project,
    RunCase,
    Target,
    TargetRevision,
)
from backend.app.evaluations.http_target import approved_endpoint
from backend.app.evaluations.schemas import (
    RUBRIC_JUDGE,
    AttemptRead,
    CaseRead,
    DatasetCase,
    DatasetCreate,
    DatasetImport,
    DatasetSnapshot,
    EvaluationCatalog,
    HttpTargetConfig,
    RunCreate,
    RunDetail,
    RunManifest,
    RunRead,
    TargetCreate,
    TargetRevisionCreate,
    TargetSnapshot,
    parse_dataset,
)
from backend.app.gateway.routing import available_models

router = APIRouter(prefix="/api/v1", tags=["evaluations"])
ScopedProject = Annotated[Project, Depends(get_project)]


def require_model(
    model_id: str, request: Request, actor: Actor, *, structured_output: bool = False
) -> None:
    models = available_models(request.app.state.settings, actor.organization_id)
    model = next((option for option in models if option.id == model_id), None)
    if model is None:
        raise ApiError(422, "unknown_model", "Select a model configured for this organization.")
    if structured_output and not model.supports_structured_output:
        raise ApiError(
            422, "unsupported_judge_model", "Select a judge that supports structured output."
        )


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
    return HttpTargetConfig(**payload.http.model_dump(), url=endpoint.url)


def require_approved_endpoint(target: HttpTargetConfig, request: Request, actor: Actor) -> None:
    if approved_endpoint(request.app.state.settings, actor.organization_id, target) is None:
        raise ApiError(
            422, "http_endpoint_unavailable", "The frozen HTTP endpoint is no longer approved."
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
    )


def dataset_snapshot(dataset: Dataset, version: DatasetVersion) -> DatasetSnapshot:
    return DatasetSnapshot(
        dataset_id=dataset.id,
        version_id=version.id,
        name=dataset.name,
        version=version.version,
        case_count=version.case_count,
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
    )
    session.add(revision)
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
        .with_for_update(of=Target)
    )
    if target is None:
        raise ApiError(404, "target_not_found", "Target not found.")
    http = freeze_http_target(payload, request, actor)
    previous = await session.scalar(
        select(func.max(TargetRevision.version)).where(TargetRevision.target_id == target.id)
    )
    revision = TargetRevision(
        target_id=target.id,
        version=(previous or 0) + 1,
        model_id=payload.model_id,
        http_config=http.model_dump(mode="json") if http is not None else None,
    )
    session.add(revision)
    await session.commit()
    return target_snapshot(target, revision)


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
        .with_for_update(of=Dataset)
    )
    if dataset is None:
        raise ApiError(404, "dataset_not_found", "Dataset not found.")
    cases = parse_dataset(payload.jsonl)
    previous = await session.scalar(
        select(func.max(DatasetVersion.version)).where(DatasetVersion.dataset_id == dataset.id)
    )
    return await save_dataset_version(session, dataset, (previous or 0) + 1, cases)


async def save_run(
    session: Session,
    project_id: UUID,
    manifest: RunManifest,
    dataset: DatasetVersion,
    rerun_of_id: UUID | None = None,
) -> RunRead:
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
    if target_config.http is not None:
        require_approved_endpoint(target_config.http, request, actor)
    elif target_config.model_id is not None:
        require_model(target_config.model_id, request, actor)
    if payload.judge is not None:
        require_model(payload.judge.model_id, request, actor, structured_output=True)
    manifest = RunManifest(
        target=target_config,
        dataset=dataset_snapshot(*dataset),
        judge=payload.judge,
        judge_grader=RUBRIC_JUDGE if payload.judge else None,
    )
    return await save_run(session, project.id, manifest, dataset[1])


async def scoped_run(run_id: UUID, session: Session, actor: Actor) -> EvaluationRun:
    run = await session.scalar(
        select(EvaluationRun)
        .join(Project)
        .where(EvaluationRun.id == run_id, Project.organization_id == actor.organization_id)
    )
    if run is None:
        raise ApiError(404, "run_not_found", "Run not found.")
    return run


@router.get("/runs/{run_id}")
async def read_run(
    run: Annotated[EvaluationRun, Depends(scoped_run)], session: Session
) -> RunDetail:
    dataset = await session.get_one(DatasetVersion, run.dataset_version_id)
    rows = await session.execute(
        select(RunCase, CaseAttempt)
        .outerjoin(
            CaseAttempt,
            and_(
                CaseAttempt.run_id == RunCase.run_id,
                CaseAttempt.case_id == RunCase.case_id,
                CaseAttempt.number == 1,
            ),
        )
        .where(RunCase.run_id == run.id)
    )
    by_id = {row.case_id: (row, attempt) for row, attempt in rows}
    cases = []
    for raw_case in dataset.cases:
        case = DatasetCase.model_validate(raw_case)
        result, attempt = by_id[case.id]
        cases.append(
            CaseRead(
                case=case,
                status=result.status,
                grades=result.grades,
                attempt=AttemptRead.model_validate(attempt) if attempt else None,
            )
        )
    return RunDetail(**RunRead.model_validate(run).model_dump(), cases=cases)


@router.post("/runs/{run_id}/rerun", status_code=202)
async def rerun(
    run: Annotated[EvaluationRun, Depends(scoped_run)],
    session: Session,
    request: Request,
    actor: Actor,
) -> RunRead:
    manifest = RunManifest.model_validate(run.manifest)
    if manifest.target.http is not None:
        require_approved_endpoint(manifest.target.http, request, actor)
    dataset = await session.get_one(DatasetVersion, run.dataset_version_id)
    return await save_run(session, run.project_id, manifest, dataset, run.id)

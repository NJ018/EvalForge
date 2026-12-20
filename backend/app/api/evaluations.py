from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy import and_, func, select

from backend.app.api.projects import Actor, Session, get_project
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
from backend.app.evaluations.schemas import (
    RUBRIC_JUDGE,
    AttemptRead,
    CaseRead,
    DatasetCase,
    DatasetCreate,
    DatasetImport,
    DatasetSnapshot,
    EvaluationCatalog,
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


def configured_models(request: Request, actor: Actor) -> list[str]:
    return available_models(request.app.state.settings, actor.organization_id)


def require_model(model_id: str, request: Request, actor: Actor) -> None:
    if model_id not in configured_models(request, actor):
        raise ApiError(422, "unknown_model", "Select a model configured for this organization.")


def target_snapshot(target: Target, revision: TargetRevision) -> TargetSnapshot:
    return TargetSnapshot(
        target_id=target.id,
        revision_id=revision.id,
        name=target.name,
        version=revision.version,
        model_id=revision.model_id,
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
    return EvaluationCatalog(
        model_ids=configured_models(request, actor),
        targets=[target_snapshot(target, revision) for target, revision in targets],
        datasets=[dataset_snapshot(dataset, version) for dataset, version in datasets],
        runs=[RunRead.model_validate(run) for run in runs],
    )


@router.post("/projects/{project_id}/targets", status_code=201)
async def create_target(
    payload: TargetCreate, project: ScopedProject, session: Session, request: Request, actor: Actor
) -> TargetSnapshot:
    require_model(payload.model_id, request, actor)
    target = Target(project_id=project.id, name=payload.name)
    session.add(target)
    await session.flush()
    revision = TargetRevision(target_id=target.id, version=1, model_id=payload.model_id)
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
    require_model(payload.model_id, request, actor)
    previous = await session.scalar(
        select(func.max(TargetRevision.version)).where(TargetRevision.target_id == target.id)
    )
    revision = TargetRevision(
        target_id=target.id, version=(previous or 0) + 1, model_id=payload.model_id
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
    require_model(target_config.model_id, request, actor)
    if payload.judge is not None:
        require_model(payload.judge.model_id, request, actor)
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
async def rerun(run: Annotated[EvaluationRun, Depends(scoped_run)], session: Session) -> RunRead:
    dataset = await session.get_one(DatasetVersion, run.dataset_version_id)
    return await save_run(
        session, run.project_id, RunManifest.model_validate(run.manifest), dataset, run.id
    )

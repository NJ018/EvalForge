from decimal import ROUND_UP, Decimal
from difflib import unified_diff
from uuid import UUID

from sqlalchemy import column, func, select, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.accounting import ledger
from backend.app.accounting.schemas import CostTotals
from backend.app.core.errors import ApiError
from backend.app.db.models import (
    Dataset,
    DatasetVersion,
    OptimizationStudy,
    PromptCandidate,
    ProviderCall,
    RefinementJob,
)
from backend.app.evaluations.results import compare_results
from backend.app.evaluations.schemas import (
    TERMINAL_RUNS,
    CallMetrics,
    PromptTrial,
    RunBudget,
    RunDetail,
    RunManifest,
)
from backend.app.refinement.budget import require_budget
from backend.app.refinement.schemas import (
    ApprovalRecord,
    CandidateRead,
    ComparisonRead,
    FrozenStudy,
    JobRead,
    RunScore,
    SelectionRecord,
    SpendRead,
    StudyRead,
    StudySummary,
)


def score(run: RunDetail) -> RunScore:
    return RunScore(
        id=run.id,
        status=run.status,
        verdict=run.result.verdict,
        pass_rate=run.result.planned_case_pass_rate,
        planned_repeats=run.result.planned_repeats,
        fully_graded_repeats=run.result.fully_graded_repeats,
        metrics=run.metrics,
    )


def comparison(current: RunDetail, baseline: RunDetail) -> ComparisonRead:
    changed = compare_results(current, baseline).changed_cases
    return ComparisonRead(
        baseline=score(baseline),
        candidate=score(current),
        regressions=[
            item.case_id
            for item in changed
            if item.baseline_status == "pass" and item.candidate_status in {"fail", "error"}
        ],
        improvements=[
            item.case_id
            for item in changed
            if item.baseline_status in {"fail", "error"} and item.candidate_status == "pass"
        ],
        changed_case_ids=[item.case_id for item in changed],
    )


def spend_read(limit: Decimal, totals: CostTotals) -> SpendRead:
    remaining = max(Decimal(0), limit - totals.committed_usd)
    unknown = totals.unknown_calls > 0
    return SpendRead(
        known_cost_usd=totals.known_usd,
        reserved_cost_usd=totals.reserved_usd,
        unsettled_cost_usd=totals.unsettled_usd,
        unsettled_cost_calls=totals.unsettled_calls,
        unknown_cost_calls=totals.unknown_calls,
        exceeded_reservation_calls=totals.exceeded_calls,
        cost_unavailable=unknown,
        remaining_usd=remaining,
        available_budget_usd=None if unknown else remaining,
    )


def available_budget(spend: SpendRead) -> Decimal:
    """The amount new study work may reserve. Refuses while any earlier charge is unknown."""
    if spend.available_budget_usd is None:
        raise ApiError(
            409,
            "study_cost_unavailable",
            "The study cannot reserve more work because an earlier call has unknown cost.",
        )
    return spend.available_budget_usd


async def study_legacy_totals(session: AsyncSession, study: OptimizationStudy) -> CostTotals:
    """Charges recorded before the provider-call ledger, which its rows do not cover."""
    reconciled = set(
        await session.scalars(
            select(ProviderCall.refinement_job_id).where(
                ProviderCall.study_id == study.id, ProviderCall.refinement_job_id.is_not(None)
            )
        )
    )
    totals = CostTotals()
    for job in await study_jobs(session, study.id):
        # Jobs claimed with a lease token record their calls in the ledger.
        if job.lease_token is None and job.status not in {"queued", "running"}:
            if job.id not in reconciled:
                metrics = CallMetrics.model_validate(job.metrics) if job.metrics else None
                totals += ledger.metrics_totals(metrics)
    runs = [
        *(
            item.development_run_id
            for item in await study_candidates(session, study.id)
            if item.development_run_id is not None
        ),
        *(
            item
            for item in (study.held_out_baseline_id, study.held_out_candidate_id)
            if item is not None
        ),
    ]
    for run_id in runs:
        totals += await ledger.run_legacy_totals(session, run_id)
    return totals


async def study_totals(session: AsyncSession, study: OptimizationStudy) -> CostTotals:
    # Trial-run and optimizer rows carry the study ID, so each call is counted once.
    totals = await ledger.scope_totals(session, ProviderCall.study_id == study.id)
    return totals + await study_legacy_totals(session, study)


async def study_spend(session: AsyncSession, study: OptimizationStudy) -> SpendRead:
    config = FrozenStudy.model_validate(study.options)
    return spend_read(config.max_cost_usd, await study_totals(session, study))


def validate_idle(jobs: list[RefinementJob], runs: list[RunDetail], spend: SpendRead) -> None:
    if any(job.status in {"queued", "running"} for job in jobs) or any(
        run.status not in TERMINAL_RUNS for run in runs
    ):
        raise ApiError(409, "study_busy", "Wait for the active study work to finish.")
    available_budget(spend)


MONEY_PRECISION = Decimal("0.00000001")


def reserved_limit(reservation: Decimal) -> Decimal:
    """Round an estimate up to the eight decimal places that run budgets store."""
    return reservation.quantize(MONEY_PRECISION, rounding=ROUND_UP)


def run_budget(reservation: Decimal) -> RunBudget:
    if not reservation:
        return RunBudget()
    return RunBudget(max_cost_usd=reserved_limit(reservation))


def trial_manifest(
    baseline: RunManifest, trial: PromptTrial, reservation: Decimal, config: FrozenStudy
) -> RunManifest:
    return baseline.model_copy(
        update={
            "prompt_trial": trial,
            "budget": run_budget(reservation).model_copy(
                update={"max_duration_seconds": baseline.budget.max_duration_seconds}
            ),
            "baseline_run_id": None,
            "model_prices": {
                mid: limit.pricing
                for mid, limit in config.prices.items()
                if limit.pricing is not None
            },
        }
    )


def require_reservation(reservations: list[Decimal], spend: SpendRead) -> None:
    # Check the raw estimates before any RunBudget exists. An estimate above the budget
    # model's 10,000 USD cap must fail as an insufficient budget, not as a server error.
    available = available_budget(spend)
    require_budget(sum(reservations, Decimal(0)), available)
    # Rounding each reservation up can still cross the remaining budget.
    require_budget(sum(map(reserved_limit, reservations), Decimal(0)), available)


async def study_candidates(session: AsyncSession, study_id: UUID) -> list[PromptCandidate]:
    return list(
        await session.scalars(
            select(PromptCandidate)
            .where(PromptCandidate.study_id == study_id)
            .order_by(PromptCandidate.created_at, PromptCandidate.id)
        )
    )


async def study_jobs(session: AsyncSession, study_id: UUID) -> list[RefinementJob]:
    return list(
        await session.scalars(
            select(RefinementJob)
            .where(RefinementJob.study_id == study_id)
            .order_by(RefinementJob.created_at, RefinementJob.id)
        )
    )


async def held_out_index(
    session: AsyncSession, project_id: UUID, version_id: UUID | None = None
) -> list[tuple[str, str, dict[str, object]]]:
    # The study setup deliberately projects only identifiers, split labels, and inputs.
    # Held-out expected answers are first loaded by the frozen held-out workflow.
    rows = (
        func.jsonb_array_elements(DatasetVersion.cases)
        .table_valued(column("value", JSONB))
        .lateral()
    )
    case = rows.c["value"]
    versions = (
        DatasetVersion.id == version_id
        if version_id is not None
        else DatasetVersion.id.in_(
            select(OptimizationStudy.held_out_version_id).where(
                OptimizationStudy.project_id == project_id,
                OptimizationStudy.held_out_baseline_id.is_not(None),
            )
        )
    )
    data = await session.execute(
        select(case["id"].astext, case["split"].astext, case["input"])
        .select_from(DatasetVersion)
        .join(Dataset, Dataset.id == DatasetVersion.dataset_id)
        .join(rows, true())
        .where(Dataset.project_id == project_id, versions)
    )
    return [(item, split or "development", messages) for item, split, messages in data]


def summary(study: OptimizationStudy) -> StudySummary:
    return StudySummary(
        id=study.id,
        development_run_id=study.development_run_id,
        held_out_version_id=study.held_out_version_id,
        optimizer_model_id=study.options["optimizer_model_id"],
        created_at=study.created_at,
    )


def candidate_diff(before: str | None, after: str) -> str:
    return "\n".join(
        unified_diff(
            (before or "").splitlines(),
            after.splitlines(),
            fromfile="baseline",
            tofile="candidate",
            lineterm="",
        )
    )


def study_read(
    study: OptimizationStudy,
    baseline: RunManifest,
    jobs: list[RefinementJob],
    candidates: list[PromptCandidate],
    runs: dict[UUID, RunDetail],
    spend: SpendRead,
) -> StudyRead:
    config = FrozenStudy.model_validate(study.options)
    prior = runs.get(study.held_out_baseline_id) if study.held_out_baseline_id else None
    final = runs.get(study.held_out_candidate_id) if study.held_out_candidate_id else None
    return StudyRead(
        **summary(study).model_dump(),
        baseline_prompt=baseline.target.system_prompt,
        constraints=baseline.target.constraints,
        failure_case_ids=config.failure_case_ids,
        max_rounds=config.max_rounds,
        max_candidates=config.max_candidates,
        max_cost_usd=config.max_cost_usd,
        rounds=[JobRead.model_validate(job, from_attributes=True) for job in jobs],
        spend=spend,
        candidates=[
            CandidateRead(
                id=item.id,
                generation_id=item.generation_id,
                prompt=item.prompt,
                rationale=item.rationale,
                source_case_ids=item.source_case_ids,
                diff=candidate_diff(baseline.target.system_prompt, item.prompt),
                development=score(runs[item.development_run_id])
                if item.development_run_id
                else None,
            )
            for item in candidates
        ],
        selection=SelectionRecord.model_validate(study.selection) if study.selection else None,
        approval=ApprovalRecord.model_validate(study.approval) if study.approval else None,
        held_out_baseline=score(prior) if prior else None,
        held_out_candidate=score(final) if final else None,
        held_out_comparison=comparison(final, prior)
        if prior and final and prior.status == final.status == "completed"
        else None,
        promoted_revision_id=study.promoted_revision_id,
    )

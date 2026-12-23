"""Provider-call ledger against PostgreSQL and Redis: reservations, crashes, and reconciliation."""

import asyncio
import json
import logging
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from secrets import token_urlsafe
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app.accounting import ledger
from backend.app.accounting.ledger import (
    MESSAGE_OVERHEAD_TOKENS,
    BudgetRefused,
    DuplicateCall,
    Outcome,
    Owner,
    Plan,
)
from backend.app.accounting.schemas import ZERO
from backend.app.core.config import ModelPricing, Settings
from backend.app.core.logging import JsonFormatter
from backend.app.db.models import (
    AuditEvent,
    EvaluationRun,
    OptimizationStudy,
    ProviderCall,
    RefinementJob,
)
from backend.app.evaluations.runner import RunExecution
from backend.app.evaluations.schemas import ExecutionPolicy
from backend.app.gateway.base import GatewayError, Message, ModelRequest, ModelResponse
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.main import create_app
from backend.app.refinement import worker as refinement_worker
from backend.app.refinement.generation import OPTIMIZER_OUTPUT_TOKENS
from backend.app.refinement.schemas import PriceLimit, RoundManifest
from backend.app.refinement.studies import study_legacy_totals
from backend.app.refinement.worker import JobMeter
from backend.app.workers.worker import apply_retention, drain_runs

pytestmark = pytest.mark.skipif(
    os.getenv("EVALFORGE_INTEGRATION") != "1",
    reason="Requires migrated PostgreSQL and Redis",
)
ROOT = Path(__file__).resolve().parents[2]
# 1 USD per input token and nothing for output, without a context limit. Its reservations come
# from the request: one token per UTF-8 byte plus the per-message allowance.
LIVE = "openai/ledger-fixture"
# 0.01 and 2 USD per million tokens with a 100,000-token context window. Every request in these
# tests fits the window even at one token per byte, so its reservations are true upper bounds.
BOUNDED = "openai/ledger-bounded"
WINDOW = 100_000
INPUT_PRICE = Decimal("0.01")
# The input part of a bounded reservation, in USD per million tokens.
FULL_WINDOW = WINDOW * INPUT_PRICE
QUESTION = "What is 2 + 2?"
RESERVATION = Decimal(len(QUESTION.encode()) + MESSAGE_OVERHEAD_TOKENS)
PRICE = {"effective_at": "2026-01-01T00:00:00Z"}


RUN = "(SELECT {column} FROM evaluation_runs WHERE id = :run)"
# The rows that one finished run needs, in foreign-key order.
SEED = {
    "organizations": "id = (SELECT organization_id FROM projects WHERE id = "
    + RUN.format(column="project_id")
    + ")",
    "projects": "id = " + RUN.format(column="project_id"),
    "targets": "id = (SELECT target_id FROM target_revisions WHERE id = "
    + RUN.format(column="target_revision_id")
    + ")",
    "target_revisions": "id = " + RUN.format(column="target_revision_id"),
    "datasets": "id = (SELECT dataset_id FROM dataset_versions WHERE id = "
    + RUN.format(column="dataset_version_id")
    + ")",
    "dataset_versions": "id = " + RUN.format(column="dataset_version_id"),
    "evaluation_runs": "id = :run",
    "run_cases": "run_id = :run",
    "case_attempts": "run_id = :run",
}


class Crash(BaseException):
    """Stops a worker like a killed process: no handler in the worker catches it."""


def reply(tokens: int | None, text: str = "4") -> ModelResponse:
    return ModelResponse(
        model_id=LIVE,
        text=text,
        input_tokens=tokens,
        output_tokens=None if tokens is None else 0,
    )


class Gateway:
    """A scripted provider. Each call takes the next step; the last step repeats."""

    def __init__(self, *steps: Any) -> None:
        self.steps = list(steps)
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            return await step(request)
        return step


class Workspace:
    def __init__(
        self, settings: Settings, client: TestClient, headers: dict[str, Any], org: UUID
    ) -> None:
        self.settings = settings
        self.client = client
        self.headers = headers
        self.organization_id = org
        self.path = self.project("Ledger fixtures")
        self.project_id = UUID(self.path.rsplit("/", 1)[1])

    def project(self, name: str, who: str = "admin") -> str:
        created = self.post("/api/v1/projects", {"name": name}, who=who)
        return f"/api/v1/projects/{created['id']}"

    def post(self, path: str, body: Any, expected: int = 201, who: str = "admin") -> Any:
        response = self.client.post(path, headers=self.headers[who], json=body)
        assert response.status_code == expected, response.text
        return response.json()

    def get(self, path: str, expected: int = 200, who: str = "admin") -> Any:
        response = self.client.get(path, headers=self.headers[who])
        assert response.status_code == expected, response.text
        return response.json()

    def target(self, model_id: str = LIVE) -> str:
        created = self.post(f"{self.path}/targets", {"name": "Target", "model_id": model_id})
        return created["revision_id"]

    def dataset(self, *case_ids: str) -> str:
        lines = [
            json.dumps(
                {
                    "id": case_id,
                    "title": case_id,
                    "input": {"messages": [{"role": "user", "content": QUESTION}]},
                    "expected": {"reference_answer": "4"},
                }
            )
            for case_id in case_ids or ("arithmetic",)
        ]
        created = self.post(f"{self.path}/datasets", {"name": "Dataset", "jsonl": "\n".join(lines)})
        return created["version_id"]

    def queue(self, model_id: str = LIVE, *case_ids: str, **options: Any) -> str:
        body = {
            "target_revision_id": self.target(model_id),
            "dataset_version_id": self.dataset(*case_ids),
            **options,
        }
        return self.post(f"{self.path}/runs", body, 202)["id"]

    def detail(self, run_id: str) -> dict[str, Any]:
        return self.get(f"/api/v1/runs/{run_id}")

    def calls(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.get(f"{self.path}/provider-calls?run_id={run_id}")
        return sorted(
            rows,
            key=lambda row: (row["case_id"], row["repeat"], row["attempt_number"], row["purpose"]),
        )

    def attempts(self, run_id: str, case: int = 0) -> list[tuple[int, int, str]]:
        return [
            (item["repeat"], item["number"], item["status"])
            for item in self.detail(run_id)["cases"][case]["attempts"]
        ]


@pytest.fixture
def workspace(monkeypatch):
    org, other = uuid4(), uuid4()
    now = datetime.now(UTC)
    credentials, headers = {}, {}
    for key, role, account in (
        ("admin", "admin", org),
        ("operator", "operator", org),
        ("viewer", "viewer", org),
        ("other", "admin", other),
    ):
        token = token_urlsafe(32)
        credentials[key] = {
            "organization_id": account,
            "token": token,
            "role": role,
            "expires_at": now + timedelta(hours=1),
        }
        headers[key] = {"Authorization": f"Bearer {token}"}
    settings = Settings(
        _env_file=None,
        app_env="test",
        access_credentials=credentials,
        live_model_keys={org: {LIVE: "synthetic-ledger-key", BOUNDED: "synthetic-ledger-key"}},
        model_registry={
            org: {
                LIVE: {
                    "pricing": {
                        **PRICE,
                        "input_usd_per_million": 1_000_000,
                        "output_usd_per_million": 0,
                    }
                },
                BOUNDED: {
                    "max_context_tokens": WINDOW,
                    "pricing": {
                        **PRICE,
                        "input_usd_per_million": float(INPUT_PRICE),
                        "output_usd_per_million": 2,
                    },
                },
            }
        },
    )
    with TestClient(create_app(settings)) as client:
        yield Workspace(settings, client, headers, org)


def use(monkeypatch, gateway: Gateway, module: str = "backend.app.evaluations.runner") -> None:
    monkeypatch.setattr(f"{module}.model_gateway", lambda *args, **kwargs: gateway)


def database[T](work: Callable[[async_sessionmaker[AsyncSession]], Awaitable[T]]) -> T:
    async def main() -> T:
        engine = create_async_engine(os.environ["DATABASE_URL"])
        try:
            return await work(async_sessionmaker(engine, expire_on_commit=False))
        finally:
            await engine.dispose()

    return asyncio.run(main())


async def expire(sessions: async_sessionmaker[AsyncSession], run_id: str) -> None:
    """Let the run's lease lapse, as it does when its worker stops renewing it."""
    async with sessions() as session, session.begin():
        await session.execute(
            update(EvaluationRun)
            .where(EvaluationRun.id == UUID(run_id))
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )


def drain(settings: Settings) -> bool:
    return asyncio.run(drain_runs(settings))


async def api(workspace: Workspace, method: str, path: str, expected: int = 200, body: Any = None):
    """Call the API from a running event loop without blocking the workers under test."""
    response = await asyncio.to_thread(
        workspace.client.request, method, path, headers=workspace.headers["admin"], json=body
    )
    assert response.status_code == expected, response.text
    return response.json()


def test_concurrent_reservations_cannot_spend_the_same_budget(workspace) -> None:
    suite = workspace.post(
        f"{workspace.path}/calibration",
        {
            "name": "Concurrency labels",
            "examples": [
                {
                    "kind": "point",
                    "id": "one",
                    "question": QUESTION,
                    "reference": "4",
                    "answer": "4",
                    "human_pass": True,
                }
            ],
        },
    )
    jobs = f"{workspace.path}/calibration/{suite['id']}/jobs"
    judge = {"model_id": MOCK_MODEL, "rubric": "Check the reference."}
    job_id = UUID(workspace.post(jobs, {"judge": judge, "max_cost_usd": "1"}, 202)["id"])
    owner = Owner(
        organization_id=workspace.organization_id,
        project_id=workspace.project_id,
        purpose="calibration",
        refinement_job_id=job_id,
    )
    plan = Plan("openai", BOUNDED, None, None, "context_limit", 1, 0, Decimal("0.6"))

    async def work(sessions: async_sessionmaker[AsyncSession]) -> list[Any]:
        async def worker(index: int) -> UUID:
            async with sessions() as session, session.begin():
                await ledger.check_budget(session, "job", job_id, Decimal(1), plan.reserved)
                call = await ledger.reserve(session, f"test:{job_id}:{index}", owner, plan, uuid4())
                # Hold the budget lock so the other worker must wait for this commit.
                await asyncio.sleep(0.3)
                return call

        return await asyncio.gather(worker(1), worker(2), return_exceptions=True)

    results = database(work)
    refused = [item for item in results if isinstance(item, BudgetRefused)]
    assert len(refused) == 1 and refused[0].code == "cost_budget_exhausted"
    assert sum(isinstance(item, UUID) for item in results) == 1
    rows = workspace.get(f"{workspace.path}/provider-calls?job_id={job_id}")
    assert [(row["status"], Decimal(row["reserved_cost_usd"])) for row in rows] == [
        ("reserved", Decimal("0.6"))
    ]
    assert Decimal(workspace.get(f"{jobs}/{job_id}")["spend"]["reserved_cost_usd"]) == Decimal(
        "0.6"
    )
    # The job runs within what is left. Finishing it releases the reservation it never used.
    assert drain(workspace.settings)
    assert workspace.get(f"{jobs}/{job_id}")["status"] == "completed"
    rows = workspace.get(f"{workspace.path}/provider-calls?job_id={job_id}")
    assert sorted((row["purpose"], row["status"], row["unsettled_reason"]) for row in rows) == [
        ("calibration", "released", "job_completed"),
        ("calibration", "settled", None),
    ]


def test_budget_is_reserved_before_dispatch(workspace, monkeypatch) -> None:
    gateway = Gateway(reply(1))
    use(monkeypatch, gateway)
    run_id = workspace.queue(budget={"max_cost_usd": str(RESERVATION - Decimal("0.5"))})
    assert drain(workspace.settings)
    result = workspace.detail(run_id)
    assert result["status"] == "budget_exhausted"
    assert result["error"]["code"] == "cost_budget_exhausted"
    assert gateway.requests == []
    assert workspace.calls(run_id) == []
    assert workspace.attempts(run_id) == []
    assert result["metrics"]["external_calls"] == 0
    assert Decimal(result["metrics"]["available_budget_usd"]) == RESERVATION - Decimal("0.5")


def test_crash_before_dispatch_releases_the_reservation(workspace, monkeypatch) -> None:
    gateway = Gateway(reply(2))
    use(monkeypatch, gateway)
    dispatch = RunExecution.dispatch

    async def crash(self: RunExecution, call_id: UUID, timeout_seconds: int) -> bool:
        raise Crash

    monkeypatch.setattr(RunExecution, "dispatch", crash)
    run_id = workspace.queue(
        execution={"max_attempts": 2}, budget={"max_cost_usd": str(RESERVATION * 2)}
    )
    with pytest.raises(Crash):
        drain(workspace.settings)
    assert [row["status"] for row in workspace.calls(run_id)] == ["reserved"]

    monkeypatch.setattr(RunExecution, "dispatch", dispatch)
    database(lambda sessions: expire(sessions, run_id))
    assert drain(workspace.settings)
    result = workspace.detail(run_id)
    assert result["status"] == "completed"
    assert workspace.attempts(run_id) == [(1, 1, "error"), (1, 2, "succeeded")]
    first, second = workspace.calls(run_id)
    # The request never left the first worker, so the recovered reservation costs nothing.
    assert (first["status"], first["unsettled_reason"]) == ("released", "worker_lost")
    assert (second["status"], Decimal(second["actual_cost_usd"])) == ("settled", 2)
    assert len(gateway.requests) == 1
    assert result["metrics"]["external_calls"] == 1
    assert Decimal(result["metrics"]["estimated_cost_usd"]) == 2


def test_crash_after_dispatch_keeps_the_charge_unknown(workspace, monkeypatch) -> None:
    gateway = Gateway(Crash(), reply(2))
    use(monkeypatch, gateway)
    run_id = workspace.queue(
        execution={"max_attempts": 2}, budget={"max_cost_usd": str(RESERVATION * 3)}
    )
    with pytest.raises(Crash):
        drain(workspace.settings)
    assert [row["status"] for row in workspace.calls(run_id)] == ["dispatched"]

    database(lambda sessions: expire(sessions, run_id))
    assert drain(workspace.settings)
    result = workspace.detail(run_id)
    # The interrupted request may have been billed. Its reservation is an estimate rather than
    # a bound, so the charge is unknown and the run cannot reserve a retry against the limit.
    assert result["status"] == "budget_exhausted"
    assert result["error"]["code"] == "cost_unavailable"
    assert len(gateway.requests) == 1
    [row] = workspace.calls(run_id)
    assert (row["status"], row["actual_cost_usd"], row["unsettled_reason"]) == (
        "unsettled",
        None,
        "worker_lost",
    )
    assert Decimal(row["reserved_cost_usd"]) == RESERVATION
    assert result["metrics"]["unknown_cost_calls"] == 1
    assert result["metrics"]["available_budget_usd"] is None
    assert result["metrics"]["estimated_cost_usd"] is None
    assert workspace.attempts(run_id) == [(1, 1, "error")]


def test_crash_after_the_response_keeps_completed_work(workspace, monkeypatch) -> None:
    gateway = Gateway(reply(2))
    use(monkeypatch, gateway)
    from backend.app.evaluations import runner

    metrics = runner.call_metrics
    seen = []

    def crash_on_second(*args: Any) -> Any:
        seen.append(args)
        if len(seen) == 2:
            # The second case's response arrived; the worker dies before recording it.
            raise Crash
        return metrics(*args)

    monkeypatch.setattr(runner, "call_metrics", crash_on_second)
    run_id = workspace.queue(LIVE, "first", "second", execution={"max_attempts": 2})
    with pytest.raises(Crash):
        drain(workspace.settings)
    before = workspace.calls(run_id)
    assert [(row["case_id"], row["status"]) for row in before] == [
        ("first", "settled"),
        ("second", "dispatched"),
    ]

    database(lambda sessions: expire(sessions, run_id))
    assert drain(workspace.settings)
    result = workspace.detail(run_id)
    assert result["status"] == "completed"
    assert len(gateway.requests) == 3
    # The completed case is not executed again and its settled charge is unchanged.
    assert workspace.attempts(run_id, 0) == [(1, 1, "succeeded")]
    assert workspace.attempts(run_id, 1) == [(1, 1, "error"), (1, 2, "succeeded")]
    after = workspace.calls(run_id)
    assert after[0] == before[0]
    assert [(row["case_id"], row["attempt_number"], row["status"]) for row in after] == [
        ("first", 1, "settled"),
        ("second", 1, "unsettled"),
        ("second", 2, "settled"),
    ]
    assert after[1]["actual_cost_usd"] is None
    totals = result["metrics"]
    assert (totals["external_calls"], totals["known_cost_calls"], totals["unknown_cost_calls"]) == (
        3,
        2,
        1,
    )
    assert Decimal(totals["known_cost_usd"]) == 4
    assert totals["estimated_cost_usd"] is None


def test_stale_worker_cannot_overwrite_recovered_state(workspace, monkeypatch) -> None:
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(request: ModelRequest) -> ModelResponse:
        entered.set()
        await release.wait()
        return reply(3, "stale output")

    gateway = Gateway(slow, reply(2))
    use(monkeypatch, gateway)
    run_id = workspace.queue(execution={"max_attempts": 2})

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> list[bool]:
        stale = asyncio.create_task(drain_runs(workspace.settings))
        await entered.wait()
        await expire(sessions, run_id)
        # Another worker reclaims the run, recovers the call, retries it, and completes the run.
        recovered = await drain_runs(workspace.settings)
        release.set()
        return [recovered, await stale]

    assert database(scenario) == [True, True]
    result = workspace.detail(run_id)
    assert result["status"] == "completed"
    attempts = result["cases"][0]["attempts"]
    assert [(item["number"], item["status"], item["output"]) for item in attempts] == [
        (1, "error", None),
        (2, "succeeded", "4"),
    ]
    assert attempts[0]["error"]["code"] == "worker_interrupted"
    first, second = workspace.calls(run_id)
    # The stale worker could not write its result, but it did record the charge it incurred.
    assert (first["status"], Decimal(first["actual_cost_usd"])) == ("settled", 3)
    assert first["unsettled_reason"] is None
    assert (second["status"], Decimal(second["actual_cost_usd"])) == ("settled", 2)
    assert Decimal(result["metrics"]["estimated_cost_usd"]) == 5


def test_lease_lost_before_dispatch_releases_without_sending(workspace, monkeypatch) -> None:
    gateway = Gateway(reply(2))
    use(monkeypatch, gateway)
    run_id = workspace.queue(execution={"max_attempts": 2})
    dispatch = RunExecution.dispatch
    lost: list[UUID] = []

    async def lose_lease(self: RunExecution, call_id: UUID, timeout_seconds: int) -> bool:
        if not lost:
            # The reservation is committed; the lease lapses before the dispatch commit.
            lost.append(call_id)
            async with self.session.begin():
                await self.session.execute(
                    update(EvaluationRun)
                    .where(EvaluationRun.id == self.run_id)
                    .values(lease_expires_at=func.now() - timedelta(seconds=1))
                )
        return await dispatch(self, call_id, timeout_seconds)

    monkeypatch.setattr(RunExecution, "dispatch", lose_lease)
    assert drain(workspace.settings)
    assert gateway.requests == []
    [row] = workspace.calls(run_id)
    assert (row["id"], row["status"], row["unsettled_reason"]) == (
        str(lost[0]),
        "released",
        "dispatch_refused",
    )
    assert workspace.attempts(run_id) == [(1, 1, "running")]

    # The next worker recovers the interrupted attempt and retries it under its own record.
    assert drain(workspace.settings)
    result = workspace.detail(run_id)
    assert result["status"] == "completed"
    assert workspace.attempts(run_id) == [(1, 1, "error"), (1, 2, "succeeded")]
    first, second = workspace.calls(run_id)
    assert first == row
    assert (second["status"], Decimal(second["actual_cost_usd"])) == ("settled", 2)
    assert len(gateway.requests) == 1
    assert result["metrics"]["external_calls"] == 1


def point_suite(workspace: Workspace, *ids: str) -> str:
    """Create a calibration suite of point labels and return its jobs path."""
    example = {"kind": "point", "question": QUESTION, "reference": "4", "answer": "4"}
    suite = workspace.post(
        f"{workspace.path}/calibration",
        {
            "name": "Lease labels",
            "examples": [{**example, "id": item, "human_pass": True} for item in ids],
        },
    )
    return f"{workspace.path}/calibration/{suite['id']}/jobs"


async def expire_job(sessions: async_sessionmaker[AsyncSession], job_id: str) -> None:
    async with sessions() as session, session.begin():
        await session.execute(
            update(RefinementJob)
            .where(RefinementJob.id == UUID(job_id))
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )


VERDICT = json.dumps({"status": "graded", "score": 1, "reason": "Matches.", "evidence": "4"})
JUDGE = {"model_id": BOUNDED, "rubric": "Check the reference."}


def test_refinement_lease_lost_before_dispatch_releases_without_sending(
    workspace, monkeypatch
) -> None:
    gateway = Gateway(
        ModelResponse(model_id=BOUNDED, text=VERDICT, input_tokens=10_000, output_tokens=10)
    )
    use(monkeypatch, gateway, "backend.app.evaluations.grading")
    jobs = point_suite(workspace, "one")
    job = workspace.post(jobs, {"judge": JUDGE, "max_cost_usd": "0.007"}, 202)
    active_job = refinement_worker.active_job
    checks: list[UUID] = []

    async def lose_lease(session: AsyncSession, job_id: UUID, token: UUID) -> Any:
        checks.append(job_id)
        if len(checks) == 2:
            # The first check reserved the call. The lease lapses before the dispatch check.
            await session.execute(
                update(RefinementJob)
                .where(RefinementJob.id == job_id)
                .values(lease_expires_at=func.now() - timedelta(seconds=1))
            )
        return await active_job(session, job_id, token)

    monkeypatch.setattr(refinement_worker, "active_job", lose_lease)
    assert drain(workspace.settings)
    assert gateway.requests == []
    [row] = workspace.get(f"{workspace.path}/provider-calls?job_id={job['id']}")
    assert (row["status"], row["unsettled_reason"]) == ("released", "dispatch_refused")

    # The stale job is failed by the next claim. Its released call costs nothing.
    monkeypatch.setattr(refinement_worker, "active_job", active_job)
    drain(workspace.settings)
    stopped = workspace.get(f"{jobs}/{job['id']}")
    assert (stopped["status"], stopped["error"]["code"]) == ("failed", "refinement_interrupted")
    assert stopped["observations"] == []
    assert (stopped["spend"]["known_cost_usd"], stopped["spend"]["reserved_cost_usd"]) == (
        "0",
        "0",
    )


def test_stale_refinement_worker_settles_only_its_own_charge(workspace, monkeypatch) -> None:
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(request: ModelRequest) -> ModelResponse:
        entered.set()
        await release.wait()
        return ModelResponse(model_id=BOUNDED, text=VERDICT, input_tokens=10_000, output_tokens=10)

    use(monkeypatch, Gateway(slow), "backend.app.evaluations.grading")
    jobs = point_suite(workspace, "one", "two")
    job = workspace.post(jobs, {"judge": JUDGE, "max_cost_usd": "0.007"}, 202)
    calls = f"{workspace.path}/provider-calls?job_id={job['id']}"
    reserved = (FULL_WINDOW + 2 * ExecutionPolicy().max_output_tokens) / 1_000_000

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> list[Any]:
        stale = asyncio.create_task(drain_runs(workspace.settings))
        await entered.wait()
        await expire_job(sessions, job["id"])
        # The next claim fails the job and holds its in-flight call at the reservation.
        await drain_runs(workspace.settings)
        recovered = await api(workspace, "GET", calls)
        release.set()
        return [recovered, await stale]

    [recovered], finished = database(scenario)
    assert finished
    assert (recovered["status"], recovered["unsettled_reason"]) == ("unsettled", "worker_lost")
    assert Decimal(recovered["reserved_cost_usd"]) == reserved
    [row] = workspace.get(calls)
    # The late response records the real charge but none of the stale worker's results.
    assert (row["status"], Decimal(row["actual_cost_usd"])) == ("settled", Decimal("0.00012"))
    assert row["revision"] == recovered["revision"] + 1
    stopped = workspace.get(f"{jobs}/{job['id']}")
    assert (stopped["status"], stopped["error"]["code"]) == ("failed", "refinement_interrupted")
    assert stopped["observations"] == []
    assert Decimal(stopped["spend"]["known_cost_usd"]) == Decimal("0.00012")
    assert stopped["spend"]["unsettled_cost_calls"] == 0


def test_duplicate_delivery_and_settlement_are_idempotent(workspace) -> None:
    run_id = workspace.queue(MOCK_MODEL)

    async def twice() -> list[bool]:
        return list(
            await asyncio.gather(drain_runs(workspace.settings), drain_runs(workspace.settings))
        )

    assert sorted(asyncio.run(twice())) == [False, True]
    [row] = workspace.calls(run_id)
    assert row["operation_key"] == f"run:{run_id}:arithmetic:1:1:target"
    assert (row["status"], row["actual_cost_usd"]) == ("settled", "0")

    async def resettle(sessions: async_sessionmaker[AsyncSession]) -> tuple[Any, ...]:
        call_id = UUID(row["id"])
        async with sessions() as session, session.begin():
            token = await session.scalar(
                select(ProviderCall.lease_token).where(ProviderCall.id == call_id)
            )
            assert token is not None
            again = await ledger.settle(session, call_id, token, Outcome(response=reply(999)))
            stranger = await ledger.settle(session, call_id, uuid4(), Outcome(response=reply(5)))
        duplicate = None
        async with sessions() as session, session.begin():
            owner = Owner(
                organization_id=workspace.organization_id,
                project_id=workspace.project_id,
                purpose="target",
            )
            plan = Plan("mock", MOCK_MODEL, None, ledger.MOCK_PRICING, "zero_price", None, 1, 0)
            try:
                await ledger.reserve(session, row["operation_key"], owner, plan, uuid4())
            except DuplicateCall as exc:
                duplicate = exc
        return again, stranger, duplicate

    again, stranger, duplicate = database(resettle)
    assert again is None and stranger is None
    assert isinstance(duplicate, DuplicateCall)
    assert workspace.calls(run_id) == [row]


def test_each_retry_reserves_and_settles_its_own_call(workspace, monkeypatch) -> None:
    transient = GatewayError("provider_transient", "The provider failed.")
    gateway = Gateway(transient, reply(3))
    use(monkeypatch, gateway)
    run_id = workspace.queue(execution={"max_attempts": 2})
    assert drain(workspace.settings)
    assert workspace.detail(run_id)["status"] == "completed"
    first, second = workspace.calls(run_id)
    assert first["operation_key"] != second["operation_key"]
    assert (
        Decimal(first["reserved_cost_usd"]) == Decimal(second["reserved_cost_usd"]) == RESERVATION
    )
    # A failed request that reached the provider may still be billed.
    assert (first["status"], first["actual_cost_usd"], first["unsettled_reason"]) == (
        "unsettled",
        None,
        "provider_transient",
    )
    assert (second["status"], Decimal(second["actual_cost_usd"])) == ("settled", 3)

    unsent = Gateway(GatewayError("model_unavailable", "Not configured.", sent=False))
    use(monkeypatch, unsent)
    refused = workspace.queue(execution={"max_attempts": 2})
    assert drain(workspace.settings)
    [row] = workspace.calls(refused)
    # The client proved nothing was sent, so the reservation is released and not retried.
    assert (row["status"], row["unsettled_reason"]) == ("released", "model_unavailable")
    metrics = workspace.detail(refused)["metrics"]
    assert (metrics["external_calls"], metrics["unknown_cost_calls"]) == (0, 0)


def test_timeouts_and_cancellation_never_assume_zero_cost(workspace, monkeypatch) -> None:
    use(monkeypatch, Gateway(GatewayError("model_timeout", "The model timed out.")))
    timed_out = workspace.queue()
    assert drain(workspace.settings)
    [row] = workspace.calls(timed_out)
    assert (row["status"], row["actual_cost_usd"], row["unsettled_reason"]) == (
        "unsettled",
        None,
        "model_timeout",
    )
    assert workspace.detail(timed_out)["metrics"]["unknown_cost_calls"] == 1

    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(request: ModelRequest) -> ModelResponse:
        entered.set()
        await release.wait()
        return reply(2)

    use(monkeypatch, Gateway(slow))
    cancelled = workspace.queue(LIVE, "first", "second")

    async def scenario() -> bool:
        worker = asyncio.create_task(drain_runs(workspace.settings))
        await entered.wait()
        response = await asyncio.to_thread(
            workspace.client.post,
            f"/api/v1/runs/{cancelled}/cancel",
            headers=workspace.headers["admin"],
        )
        assert response.json()["status"] == "cancelling"
        release.set()
        return await worker

    assert asyncio.run(scenario())
    assert workspace.detail(cancelled)["status"] == "cancelled"
    [row] = workspace.calls(cancelled)
    # The in-flight call finished after cancellation and keeps its full charge.
    assert (row["case_id"], row["status"], Decimal(row["actual_cost_usd"])) == (
        "first",
        "settled",
        2,
    )


def test_charge_above_the_reservation_is_recorded_in_full(workspace, monkeypatch) -> None:
    use(monkeypatch, Gateway(reply(100)))
    run_id = workspace.queue(
        execution={"repeats_per_case": 2}, budget={"max_cost_usd": str(RESERVATION + 4)}
    )
    assert drain(workspace.settings)
    result = workspace.detail(run_id)
    assert result["status"] == "budget_exhausted"
    assert result["error"]["code"] == "cost_budget_exhausted"
    [row] = workspace.calls(run_id)
    assert Decimal(row["actual_cost_usd"]) == 100
    assert Decimal(row["reserved_cost_usd"]) == RESERVATION
    metrics = result["metrics"]
    assert Decimal(metrics["known_cost_usd"]) == 100
    assert metrics["exceeded_reservation_calls"] == 1
    assert Decimal(metrics["exceeded_reservation_usd"]) == 100 - RESERVATION
    assert Decimal(metrics["available_budget_usd"]) == 0
    report = workspace.client.get(
        f"/api/v1/runs/{run_id}/report/export?format=markdown", headers=workspace.headers["admin"]
    )
    assert report.status_code == 200, report.text
    assert "- Known actual cost 100 USD from 1 calls" in report.text
    assert f"- Calls charged above their reservation 1, {100 - RESERVATION} USD" in report.text
    assert f"- Cost limit {RESERVATION + 4} USD · Available 0 USD" in report.text


def test_mock_calls_are_settled_at_their_configured_zero_price(workspace) -> None:
    run_id = workspace.queue(
        MOCK_MODEL, judge={"model_id": MOCK_MODEL, "rubric": "Match the reference."}
    )
    assert drain(workspace.settings)
    rows = workspace.calls(run_id)
    assert [(row["purpose"], row["basis"], row["status"]) for row in rows] == [
        ("judge", "zero_price", "settled"),
        ("target", "zero_price", "settled"),
    ]
    assert all(row["actual_cost_usd"] == row["reserved_cost_usd"] == "0" for row in rows)
    assert all(row["pricing"]["source"] == "mock" for row in rows)
    metrics = workspace.detail(run_id)["metrics"]
    assert (metrics["estimated_cost_usd"], metrics["known_cost_calls"]) == ("0", 2)
    assert metrics["unknown_cost_calls"] == 0


def delete_calls(run_id: str) -> None:
    """Remove a run's ledger rows so it looks like a run recorded before the ledger existed."""

    async def work(sessions: async_sessionmaker[AsyncSession]) -> None:
        async with sessions() as session, session.begin():
            await session.execute(
                text("DELETE FROM provider_calls WHERE run_id = :run"), {"run": run_id}
            )

    database(work)


def test_legacy_unknown_costs_stay_unknown_until_reconciled(workspace, monkeypatch) -> None:
    use(monkeypatch, Gateway(reply(None)))
    run_id = workspace.queue()
    assert drain(workspace.settings)
    delete_calls(run_id)
    metrics = workspace.detail(run_id)["metrics"]
    assert (metrics["external_calls"], metrics["unknown_cost_calls"]) == (1, 1)
    assert metrics["known_cost_usd"] is None

    body = {
        "purpose": "target",
        "run_id": run_id,
        "case_id": "arithmetic",
        "repeat": 1,
        "attempt_number": 1,
        "actual_cost_usd": "0.5",
        "evidence": "Provider invoice line 42 for the synthetic fixture request.",
    }
    path = f"{workspace.path}/provider-calls/legacy-reconciliations"
    workspace.post(path, body, 403, who="operator")
    workspace.post(path, body, 403, who="viewer")
    workspace.post(path, body, 404, who="other")
    workspace.post(path, {**body, "case_id": "missing"}, 404)
    reconciled = workspace.post(path, body)
    assert (reconciled["status"], reconciled["basis"]) == ("reconciled", "legacy")
    assert (reconciled["actual_cost_usd"], reconciled["reserved_cost_usd"]) == ("0.5", None)
    [record] = reconciled["reconciliations"]
    assert (record["previous_status"], record["previous_actual_cost_usd"]) == ("unsettled", None)
    assert record["credential_id"] == "admin" and record["request_id"]
    assert record["evidence"] == body["evidence"]
    metrics = workspace.detail(run_id)["metrics"]
    # The reconciled row replaces the legacy charge instead of adding to it.
    assert (metrics["external_calls"], metrics["unknown_cost_calls"]) == (1, 0)
    assert Decimal(metrics["estimated_cost_usd"]) == Decimal("0.5")
    again = workspace.post(path, body, 409)
    assert again["error"]["code"] == "call_not_legacy"

    use(monkeypatch, Gateway(reply(2)))
    known = workspace.queue()
    assert drain(workspace.settings)
    delete_calls(known)
    refused = workspace.post(path, {**body, "run_id": known}, 409)
    assert refused["error"]["code"] == "cost_already_known"


def test_reconciliation_is_restricted_and_audited(workspace, monkeypatch) -> None:
    use(monkeypatch, Gateway(reply(None)))
    run_id = workspace.queue()
    assert drain(workspace.settings)
    [row] = workspace.calls(run_id)
    # Reserved, dispatched, then unsettled: each change of state is a new revision.
    assert (row["status"], row["revision"]) == ("unsettled", 2)
    path = f"{workspace.path}/provider-calls/{row['id']}"
    assert workspace.get(path, who="viewer")["reconciliations"] == []
    body = {
        "revision": 2,
        "actual_cost_usd": "0.000123456789",
        "input_tokens": 12,
        "output_tokens": 0,
        "evidence": "Provider usage export for request fixture-1.",
    }
    workspace.post(f"{path}/reconciliations", body, 403, who="operator")
    workspace.post(f"{path}/reconciliations", body, 403, who="viewer")
    workspace.post(f"{path}/reconciliations", body, 404, who="other")
    for invalid in (
        {**body, "actual_cost_usd": "-1"},
        {**body, "evidence": " "},
        {**body, "evidence": "bad\u0000value"},
        {**body, "actual_cost_usd": "NaN"},
    ):
        workspace.post(f"{path}/reconciliations", invalid, 422)
    stale = workspace.post(f"{path}/reconciliations", {**body, "revision": 1}, 409)
    assert stale["error"]["code"] == "reconciliation_conflict"

    first = workspace.post(f"{path}/reconciliations", body)
    assert (first["status"], first["actual_cost_usd"], first["revision"]) == (
        "reconciled",
        "0.000123456789",
        3,
    )
    corrected = workspace.post(
        f"{path}/reconciliations",
        {**body, "revision": 3, "actual_cost_usd": "0.0002", "evidence": "Corrected invoice."},
    )
    records = corrected["reconciliations"]
    assert [(item["previous_status"], item["previous_actual_cost_usd"]) for item in records] == [
        ("unsettled", None),
        ("reconciled", "0.000123456789"),
    ]
    assert all(Decimal(item["reserved_cost_usd"]) == RESERVATION for item in records)
    assert [item["actual_cost_usd"] for item in records] == ["0.000123456789", "0.0002"]
    assert corrected["revision"] == 4

    async def audit(sessions: async_sessionmaker[AsyncSession]) -> list[str]:
        async with sessions() as session:
            return list(
                await session.scalars(
                    select(AuditEvent.credential_id).where(
                        AuditEvent.resource_id == UUID(row["id"]),
                        AuditEvent.action == "provider_call.reconciled",
                    )
                )
            )

    assert database(audit) == ["admin", "admin"]
    metrics = workspace.detail(run_id)["metrics"]
    assert Decimal(metrics["estimated_cost_usd"]) == Decimal("0.0002")

    use(monkeypatch, Gateway(GatewayError("model_unavailable", "Not configured.", sent=False)))
    released = workspace.queue()
    assert drain(workspace.settings)
    [unsent] = workspace.calls(released)
    refused = workspace.post(
        f"{workspace.path}/provider-calls/{unsent['id']}/reconciliations", body, 409
    )
    assert refused["error"]["code"] == "call_not_reconcilable"


def late_response(workspace: Workspace, monkeypatch, *, admin_first: bool) -> dict[str, Any]:
    """Recover a call whose worker lost its lease mid-request, then let an administrator and the
    stale worker's late response both try to record its charge, in the given order."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(request: ModelRequest) -> ModelResponse:
        entered.set()
        await release.wait()
        return reply(3, "stale output")

    use(monkeypatch, Gateway(slow, reply(2)))
    run_id = workspace.queue(execution={"max_attempts": 2})
    calls = f"{workspace.path}/provider-calls"

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> dict[str, Any]:
        stale = asyncio.create_task(drain_runs(workspace.settings))
        await entered.wait()
        await expire(sessions, run_id)
        # Recovery marks the stale call unsettled and completes the run with attempt 2.
        assert await drain_runs(workspace.settings)
        rows = await api(workspace, "GET", f"{calls}?run_id={run_id}")
        [before] = [item for item in rows if item["attempt_number"] == 1]
        assert (before["status"], before["unsettled_reason"]) == ("unsettled", "worker_lost")
        path = f"{calls}/{before['id']}/reconciliations"
        body = {
            "revision": before["revision"],
            "actual_cost_usd": "0.5",
            "evidence": "Provider usage export line 9.",
        }
        result: dict[str, Any] = {"before": before}
        if admin_first:
            result["reconciled"] = await api(workspace, "POST", path, 201, body)
        release.set()
        assert await stale
        if not admin_first:
            result["conflict"] = await api(workspace, "POST", path, 409, body)
        result["after"] = await api(workspace, "GET", f"{calls}/{before['id']}")
        return result

    return database(scenario)


class Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_reconciliation_before_a_late_response_stands(workspace, monkeypatch) -> None:
    records = Records()
    accounting = logging.getLogger("evalforge.accounting")
    accounting.addHandler(records)
    try:
        result = late_response(workspace, monkeypatch, admin_first=True)
    finally:
        accounting.removeHandler(records)
    reconciled, after = result["reconciled"], result["after"]
    assert reconciled["revision"] == result["before"]["revision"] + 1
    # The late response changed nothing: the administrator's charge and revision stand.
    assert (after["status"], after["actual_cost_usd"], after["revision"]) == (
        "reconciled",
        "0.5",
        reconciled["revision"],
    )
    assert [item["previous_status"] for item in after["reconciliations"]] == ["unsettled"]
    # The worker's differing observation is not lost: it is logged for review.
    [record] = [
        item
        for item in records.records
        if item.getMessage() == "provider_call.outcome_after_reconciliation"
    ]
    event = json.loads(JsonFormatter().format(record))
    assert (event["call_id"], Decimal(event["observed_cost_usd"]), event["input_tokens"]) == (
        after["id"],
        3,
        3,
    )


def test_late_settlement_invalidates_a_stale_reconciliation(workspace, monkeypatch) -> None:
    result = late_response(workspace, monkeypatch, admin_first=False)
    conflict, after = result["conflict"], result["after"]
    assert conflict["error"]["code"] == "reconciliation_conflict"
    # The real charge arrived after the administrator loaded the call, so the reviewed revision
    # is stale and the settled charge stays as recorded.
    assert (after["status"], Decimal(after["actual_cost_usd"]), after["reconciliations"]) == (
        "settled",
        3,
        [],
    )
    assert after["revision"] == result["before"]["revision"] + 1
    corrected = workspace.post(
        f"{workspace.path}/provider-calls/{after['id']}/reconciliations",
        {
            "revision": after["revision"],
            "actual_cost_usd": "3.25",
            "evidence": "Invoice shows a surcharge.",
        },
    )
    [record] = corrected["reconciliations"]
    assert (record["previous_status"], Decimal(record["previous_actual_cost_usd"])) == (
        "settled",
        3,
    )


def test_concurrent_settlement_and_reconciliation_are_serialized(workspace, monkeypatch) -> None:
    use(monkeypatch, Gateway(reply(None)))
    run_id = workspace.queue()
    assert drain(workspace.settings)
    [row] = workspace.calls(run_id)
    assert row["status"] == "unsettled"
    path = f"{workspace.path}/provider-calls/{row['id']}/reconciliations"
    body = {"revision": row["revision"], "actual_cost_usd": "0.5", "evidence": "Usage export."}

    async def scenario(sessions: async_sessionmaker[AsyncSession]) -> Any:
        locked = asyncio.Event()

        async def settle_late() -> str | None:
            async with sessions() as session, session.begin():
                token = await session.scalar(
                    select(ProviderCall.lease_token).where(ProviderCall.id == UUID(row["id"]))
                )
                assert token is not None
                status = await ledger.settle(
                    session, UUID(row["id"]), token, Outcome(response=reply(4))
                )
                locked.set()
                # The reconciliation request arrives while this settlement holds the row.
                await asyncio.sleep(0.5)
                return status

        worker = asyncio.create_task(settle_late())
        await locked.wait()
        conflict = await api(workspace, "POST", path, 409, body)
        return await worker, conflict

    status, conflict = database(scenario)
    assert status == "settled"
    assert conflict["error"]["code"] == "reconciliation_conflict"
    [after] = workspace.calls(run_id)
    assert (after["status"], Decimal(after["actual_cost_usd"])) == ("settled", 4)
    assert after["revision"] == row["revision"] + 1


def test_ledger_is_scoped_to_its_project(workspace) -> None:
    run_id = workspace.queue(MOCK_MODEL)
    assert drain(workspace.settings)
    [row] = workspace.calls(run_id)
    sibling = workspace.project("Sibling project")
    assert workspace.get(f"{sibling}/provider-calls") == []
    workspace.get(f"{sibling}/provider-calls/{row['id']}", 404)
    workspace.get(f"{workspace.path}/provider-calls/{row['id']}", 404, who="other")
    workspace.get(f"{workspace.path}/provider-calls", 404, who="other")
    assert [item["id"] for item in workspace.get(f"{workspace.path}/provider-calls")] == [row["id"]]


def test_expired_ledger_leases_are_recovered_conservatively(workspace) -> None:
    organization_id = workspace.organization_id
    owner = Owner(organization_id=organization_id, project_id=workspace.project_id, purpose="draft")
    soft = Plan("openai", LIVE, None, None, "request_estimate", 10, 0, Decimal(10))
    free = Plan("mock", MOCK_MODEL, None, ledger.MOCK_PRICING, "zero_price", None, 1, Decimal(0))

    async def prepare(sessions: async_sessionmaker[AsyncSession]) -> dict[str, UUID]:
        token = uuid4()
        ids = {}
        async with sessions() as session, session.begin():
            for name, plan, dispatched in (
                ("reserved", soft, False),
                ("dispatched", soft, True),
                ("free", free, True),
                ("current", soft, True),
            ):
                ids[name] = await ledger.reserve(session, f"test:{uuid4()}", owner, plan, token)
                if dispatched:
                    await ledger.mark_dispatched(session, ids[name], token, 30)
            await session.execute(
                update(ProviderCall)
                .where(ProviderCall.id.in_([ids["reserved"], ids["dispatched"], ids["free"]]))
                .values(lease_expires_at=func.now() - timedelta(seconds=1))
            )
        return ids

    ids = database(prepare)
    asyncio.run(apply_retention(workspace.settings))

    async def states(sessions: async_sessionmaker[AsyncSession]) -> dict[str, tuple[Any, ...]]:
        async with sessions() as session:
            rows = {
                row.id: (row.status, row.actual_cost_usd, row.unsettled_reason)
                for row in await session.scalars(
                    select(ProviderCall).where(ProviderCall.id.in_(ids.values()))
                )
            }
        return {name: rows[call_id] for name, call_id in ids.items()}

    assert database(states) == {
        "reserved": ("released", None, "lease_expired"),
        "dispatched": ("unsettled", None, "lease_expired"),
        "free": ("settled", Decimal(0), "lease_expired"),
        "current": ("dispatched", None, None),
    }


def test_calibration_calls_are_reserved_and_settled(workspace, monkeypatch) -> None:
    verdict = json.dumps({"status": "graded", "score": 1, "reason": "Matches.", "evidence": "4"})
    gateway = Gateway(
        ModelResponse(model_id=BOUNDED, text=verdict, input_tokens=10_000, output_tokens=10)
    )
    use(monkeypatch, gateway, "backend.app.evaluations.grading")
    example = {
        "kind": "point",
        "question": QUESTION,
        "reference": "4",
        "answer": "4",
        "human_pass": True,
    }
    suite = workspace.post(
        f"{workspace.path}/calibration",
        {
            "name": "Ledger labels",
            "examples": [{**example, "id": "one"}, {**example, "id": "two"}],
        },
    )
    jobs = f"{workspace.path}/calibration/{suite['id']}/jobs"
    judge = {"model_id": BOUNDED, "rubric": "Check the reference."}
    job = workspace.post(jobs, {"judge": judge, "max_cost_usd": "0.007"}, 202)
    assert job["spend"]["known_cost_usd"] == "0"
    assert drain(workspace.settings)
    result = workspace.get(f"{jobs}/{job['id']}")
    assert result["status"] == "completed", result
    rows = workspace.get(f"{workspace.path}/provider-calls?job_id={job['id']}")
    output = ExecutionPolicy().max_output_tokens
    assert [(row["purpose"], row["basis"], row["status"]) for row in rows] == [
        ("calibration", "context_limit", "settled")
    ] * 2
    for row in rows:
        assert Decimal(row["reserved_cost_usd"]) == (FULL_WINDOW + 2 * output) / 1_000_000
        assert Decimal(row["actual_cost_usd"]) == Decimal("0.00012")
    assert Decimal(result["spend"]["known_cost_usd"]) == Decimal("0.00024")
    assert Decimal(result["spend"]["remaining_usd"]) == Decimal("0.007") - Decimal("0.00024")
    assert result["spend"]["available_budget_usd"] == result["spend"]["remaining_usd"]

    # Without usage, each charge is held at its context-bound reservation, never at zero.
    silent = Gateway(ModelResponse(model_id=BOUNDED, text=verdict))
    use(monkeypatch, silent, "backend.app.evaluations.grading")
    held = workspace.post(jobs, {"judge": judge, "max_cost_usd": "0.007"}, 202)
    assert drain(workspace.settings)
    finished = workspace.get(f"{jobs}/{held['id']}")
    assert finished["status"] == "completed", finished
    rows = workspace.get(f"{workspace.path}/provider-calls?job_id={held['id']}")
    assert [(row["status"], row["actual_cost_usd"]) for row in rows] == [("unsettled", None)] * 2
    reserved = (FULL_WINDOW + 2 * output) / 1_000_000
    assert finished["spend"]["unsettled_cost_calls"] == 2
    assert Decimal(finished["spend"]["unsettled_cost_usd"]) == 2 * reserved
    assert finished["spend"]["known_cost_usd"] == "0"
    assert Decimal(finished["spend"]["remaining_usd"]) == Decimal("0.007") - 2 * reserved
    # Unsettled at a proven maximum, so the balance is still known.
    assert finished["spend"]["available_budget_usd"] == finished["spend"]["remaining_usd"]

    # A judge that reports far more usage than its reservation stops the job after one call.
    heavy = Gateway(
        ModelResponse(model_id=BOUNDED, text=verdict, input_tokens=1_000_000, output_tokens=10)
    )
    use(monkeypatch, heavy, "backend.app.evaluations.grading")
    over = workspace.post(jobs, {"judge": judge, "max_cost_usd": "0.007"}, 202)
    assert drain(workspace.settings)
    stopped = workspace.get(f"{jobs}/{over['id']}")
    assert stopped["status"] == "failed"
    assert stopped["error"]["code"] == "calibration_budget_exhausted"
    assert len(heavy.requests) == 1
    [row] = workspace.get(f"{workspace.path}/provider-calls?job_id={over['id']}")
    assert Decimal(row["actual_cost_usd"]) == Decimal("0.01002")
    assert stopped["spend"]["exceeded_reservation_calls"] == 1


def color_study(workspace: Workspace) -> tuple[str, str, str]:
    """A 1 USD study over a mock baseline that fails its development case.

    Returns the study ID, its API path, and the baseline run ID.
    """

    def dataset(case_id: str, split: str, question: str, answer: str) -> str:
        case = {
            "id": case_id,
            "title": "Synthetic color card",
            "split": split,
            "input": {"messages": [{"role": "user", "content": question}]},
            "expected": {"reference_answer": answer},
        }
        body = {"name": split, "jsonl": json.dumps(case)}
        return workspace.post(f"{workspace.path}/datasets", body)["version_id"]

    target = workspace.post(
        f"{workspace.path}/targets",
        {
            "name": "Color card",
            "model_id": MOCK_MODEL,
            "system_prompt": "Answer the fixture question.",
            "constraints": ["Use the synthetic color vocabulary."],
        },
    )
    development = dataset(
        "development_card",
        "development",
        "Return the color code for the synthetic development card.",
        "blue",
    )
    held = dataset(
        "held_card", "held_out", "Return the color code for the synthetic validation card.", "green"
    )
    baseline = workspace.post(
        f"{workspace.path}/runs",
        {"target_revision_id": target["revision_id"], "dataset_version_id": development},
        202,
    )["id"]
    assert drain(workspace.settings)
    study = workspace.post(
        f"{workspace.path}/optimization",
        {
            "development_run_id": baseline,
            "held_out_version_id": held,
            "failure_case_ids": ["development_card"],
            "optimizer_model_id": BOUNDED,
            "max_rounds": 2,
            "max_candidates": 2,
            "max_cost_usd": "1",
        },
    )
    return study["id"], f"{workspace.path}/optimization/{study['id']}", baseline


OPTIMIZER_BATCH = {
    "candidates": [
        {
            "prompt": "Answer with the reference value only.",
            "rationale": "The development case expects the reference value.",
            "source_case_ids": ["development_card"],
        }
    ]
}


def test_optimizer_calls_reserve_against_the_study_budget(workspace, monkeypatch) -> None:
    study_id, study_path, _ = color_study(workspace)
    gateway = Gateway(
        ModelResponse(
            model_id=BOUNDED,
            text=json.dumps(OPTIMIZER_BATCH),
            input_tokens=50_000,
            output_tokens=40,
        )
    )
    use(monkeypatch, gateway, "backend.app.refinement.generation")
    workspace.post(f"{study_path}/rounds", {"count": 1}, 202)
    assert drain(workspace.settings)
    [row] = workspace.get(f"{workspace.path}/provider-calls?study_id={study_id}")
    reservation = (FULL_WINDOW + 2 * OPTIMIZER_OUTPUT_TOKENS) / 1_000_000
    assert (row["purpose"], row["status"], row["basis"]) == (
        "optimizer",
        "settled",
        "context_limit",
    )
    assert Decimal(row["reserved_cost_usd"]) == reservation
    assert Decimal(row["actual_cost_usd"]) == Decimal("0.00058")
    spend = workspace.get(study_path)["spend"]
    assert Decimal(spend["known_cost_usd"]) == Decimal("0.00058")

    workspace.post(f"{study_path}/rounds", {"count": 1}, 202)
    # Another worker reserves most of the remaining study budget after the round was queued.
    competing = Decimal(1) - Decimal("0.00058") - reservation + Decimal("0.000001")

    async def compete(sessions: async_sessionmaker[AsyncSession]) -> None:
        owner = Owner(
            organization_id=workspace.organization_id,
            project_id=workspace.project_id,
            purpose="optimizer",
            study_id=UUID(study_id),
        )
        plan = Plan("openai", BOUNDED, None, None, "context_limit", 1, 0, competing)
        async with sessions() as session, session.begin():
            await ledger.reserve(session, f"test:{uuid4()}", owner, plan, uuid4())

    database(compete)
    assert drain(workspace.settings)
    assert len(gateway.requests) == 1
    rounds = workspace.get(study_path)["rounds"]
    assert [item["error"]["code"] for item in rounds if item["error"]] == [
        "refinement_budget_insufficient"
    ]
    spend = workspace.get(study_path)["spend"]
    assert Decimal(spend["reserved_cost_usd"]) == competing


def test_jobs_sharing_a_study_budget_cannot_reserve_the_same_balance(
    workspace, monkeypatch
) -> None:
    study_id, study_path, baseline = color_study(workspace)
    study = UUID(study_id)
    reservation = (FULL_WINDOW + 2 * OPTIMIZER_OUTPUT_TOKENS) / 1_000_000
    # Leave room for one more optimizer reservation, not two.
    taken = Decimal(1) - reservation * Decimal("1.5")
    prices = {
        BOUNDED: PriceLimit(
            pricing=ModelPricing(
                **PRICE, input_usd_per_million=float(INPUT_PRICE), output_usd_per_million=2
            ),
            max_context_tokens=WINDOW,
        )
    }
    manifest = RoundManifest(count=1, optimizer_model_id=BOUNDED, prices=prices)
    # The API never runs two rounds of one study at once. These two running jobs check that the
    # ledger still serializes them if that guard were bypassed.
    leases = {uuid4(): uuid4(), uuid4(): uuid4()}

    def owner(purpose: str, **fields: Any) -> Owner:
        return Owner(
            organization_id=workspace.organization_id,
            project_id=workspace.project_id,
            purpose=purpose,  # type: ignore[arg-type]
            study_id=study,
            **fields,
        )

    async def prepare(sessions: async_sessionmaker[AsyncSession]) -> None:
        async with sessions() as session, session.begin():
            for job_id, token in leases.items():
                session.add(
                    RefinementJob(
                        id=job_id,
                        study_id=study,
                        status="running",
                        manifest=manifest.model_dump(mode="json"),
                        lease_token=token,
                        lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
                    )
                )
            plan = Plan("openai", BOUNDED, None, None, "context_limit", 1, 0, taken)
            await ledger.reserve(session, f"test:{uuid4()}", owner("optimizer"), plan, uuid4())

    database(prepare)
    reserve = ledger.reserve

    async def slow_reserve(*args: Any) -> UUID:
        call_id = await reserve(*args)
        # Hold the owner lock so that the competing reservation must wait for this commit.
        await asyncio.sleep(0.3)
        return call_id

    monkeypatch.setattr(ledger, "reserve", slow_reserve)
    request = ModelRequest(
        model_id=BOUNDED,
        messages=[Message(role="user", content=QUESTION)],
        max_output_tokens=OPTIMIZER_OUTPUT_TOKENS,
    )

    async def race(sessions: async_sessionmaker[AsyncSession]) -> list[Any]:
        async def optimizer(job_id: UUID, token: UUID) -> UUID:
            async def check(session: AsyncSession, reserved: Decimal | None) -> None:
                legacy = await study_legacy_totals(
                    session, await session.get_one(OptimizationStudy, study)
                )
                await ledger.check_budget(session, "study", study, Decimal(1), reserved, legacy)

            async with sessions() as session:
                meter = JobMeter(
                    session,
                    job_id,
                    token,
                    owner("optimizer", refinement_job_id=job_id),
                    prices,
                    check,
                )
                return await meter.open(request)

        async def trial() -> UUID:
            # A trial-run call locks its run and takes a key-share lock on the study row through
            # the foreign key, while the optimizer holds the study row for update.
            free = Plan("mock", MOCK_MODEL, None, ledger.MOCK_PRICING, "zero_price", None, 1, ZERO)
            attempt = {"case_id": "development_card", "repeat": 1, "attempt_number": 1}
            async with sessions() as session, session.begin():
                await ledger.check_budget(session, "run", UUID(baseline), Decimal(1), ZERO)
                return await ledger.reserve(
                    session,
                    f"test:{uuid4()}",
                    owner("judge", run_id=UUID(baseline), **attempt),
                    free,
                    uuid4(),
                )

        work = [optimizer(job_id, token) for job_id, token in leases.items()]
        # A deadlock would surface as an error or a timeout here.
        return await asyncio.wait_for(asyncio.gather(*work, trial(), return_exceptions=True), 30)

    *optimizers, trial = database(race)
    refused = [item for item in optimizers if isinstance(item, BudgetRefused)]
    assert len(refused) == 1 and refused[0].code == "cost_budget_exhausted", optimizers
    assert sum(isinstance(item, UUID) for item in optimizers) == 1
    assert isinstance(trial, UUID), trial
    rows = workspace.get(f"{workspace.path}/provider-calls?study_id={study_id}")
    assert sorted(row["status"] for row in rows if row["purpose"] == "optimizer") == [
        "dispatched",
        "reserved",
    ]
    spend = workspace.get(study_path)["spend"]
    assert Decimal(spend["reserved_cost_usd"]) == taken + reservation
    assert Decimal(spend["remaining_usd"]) == reservation / 2
    assert Decimal(spend["available_budget_usd"]) == reservation / 2


def test_an_unknown_study_charge_leaves_no_available_budget(workspace) -> None:
    study_id, study_path, _ = color_study(workspace)

    async def lose_call(sessions: async_sessionmaker[AsyncSession]) -> None:
        owner = Owner(
            organization_id=workspace.organization_id,
            project_id=workspace.project_id,
            purpose="optimizer",
            study_id=UUID(study_id),
        )
        # A request that might not fit its window: the reservation is only an estimate.
        plan = Plan("openai", BOUNDED, None, None, "request_estimate", 1, 0, Decimal("0.001"))
        token = uuid4()
        async with sessions() as session, session.begin():
            call_id = await ledger.reserve(session, f"test:{uuid4()}", owner, plan, token)
            assert await ledger.mark_dispatched(session, call_id, token, 30)
            await ledger.recover(session, ProviderCall.id == call_id, "worker_lost")

    database(lose_call)
    spend = workspace.get(study_path)["spend"]
    assert (spend["unknown_cost_calls"], spend["cost_unavailable"]) == (1, True)
    assert spend["available_budget_usd"] is None
    # The calculated remainder leaves the unknown call out, so it is not a balance.
    assert Decimal(spend["remaining_usd"]) == Decimal(1)
    refused = workspace.post(f"{study_path}/rounds", {"count": 1}, 409)
    assert refused["error"]["code"] == "study_cost_unavailable"


def test_study_work_is_serialized_so_allocations_never_overlap(workspace, monkeypatch) -> None:
    _, study_path, _ = color_study(workspace)
    reply_batch = ModelResponse(
        model_id=BOUNDED, text=json.dumps(OPTIMIZER_BATCH), input_tokens=50_000, output_tokens=40
    )
    use(monkeypatch, Gateway(reply_batch), "backend.app.refinement.generation")
    rounds = f"{study_path}/rounds"
    workspace.post(rounds, {"count": 1}, 202)
    # Trial runs spend from allocations made when they are queued. Only one piece of study work
    # is active at a time, so no allocation overlaps another one or a live optimizer reservation.
    assert workspace.post(rounds, {"count": 1}, 409)["error"]["code"] == "study_busy"
    assert drain(workspace.settings)
    [candidate] = workspace.get(study_path)["candidates"]
    workspace.post(f"{study_path}/candidates/{candidate['id']}/evaluate", None, 202)
    assert workspace.post(rounds, {"count": 1}, 409)["error"]["code"] == "study_busy"
    assert drain(workspace.settings)
    view = workspace.get(study_path)
    assert all(item["status"] not in {"queued", "running"} for item in view["rounds"])
    # Idle again, so the next round is accepted. Run it so no work is left for other tests.
    workspace.post(rounds, {"count": 1}, 202)
    assert drain(workspace.settings)


def test_draft_calls_are_recorded_even_when_the_draft_fails(workspace, monkeypatch) -> None:
    gateway = Gateway(
        ModelResponse(model_id=BOUNDED, text="not a draft", input_tokens=50_000, output_tokens=20)
    )
    use(monkeypatch, gateway, "backend.app.evaluations.authoring")
    failed = workspace.post(
        f"{workspace.path}/drafts/plan",
        {
            "model_id": BOUNDED,
            "target_revision_id": workspace.target(),
            "objective": "Check arithmetic answers.",
        },
        502,
    )
    assert failed["error"]["code"] == "invalid_draft"
    [row] = workspace.get(f"{workspace.path}/provider-calls")
    assert (row["purpose"], row["status"], row["basis"]) == ("draft", "settled", "context_limit")
    assert Decimal(row["actual_cost_usd"]) == Decimal("0.00054")
    assert Decimal(row["reserved_cost_usd"]) == (FULL_WINDOW + 2 * 4096) / 1_000_000


def test_migration_round_trip_preserves_history_without_backfill(workspace) -> None:
    run_id = workspace.queue(MOCK_MODEL)
    assert drain(workspace.settings)
    url = make_url(os.environ["DATABASE_URL"])
    name = f"evalforge_migration_{uuid4().hex[:12]}"
    scratch = url.set(database=name).render_as_string(hide_password=False)

    def alembic(*args: str) -> None:
        subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=ROOT,
            env={**os.environ, "DATABASE_URL": scratch},
            check=True,
            capture_output=True,
        )

    async def admin(statement: str) -> None:
        engine = create_async_engine(
            url.set(database="postgres").render_as_string(hide_password=False),
            isolation_level="AUTOCOMMIT",
        )
        try:
            async with engine.connect() as connection:
                await connection.execute(text(statement))
        finally:
            await engine.dispose()

    async def snapshot() -> dict[str, Any]:
        engine = create_async_engine(scratch)
        try:
            async with engine.connect() as connection:
                tables = set(
                    await connection.scalars(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                )
                columns = set(
                    await connection.scalars(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_name = 'refinement_jobs'"
                        )
                    )
                )
                data = {}
                for table in ("evaluation_runs", "case_attempts", "run_cases", "refinement_jobs"):
                    data[table] = list(
                        await connection.scalars(
                            text(
                                f"SELECT (to_jsonb(t) - 'lease_token')::text FROM {table} AS t "
                                "ORDER BY 1"
                            )
                        )
                    )
                ledger_rows = (
                    await connection.scalar(text("SELECT count(*) FROM provider_calls"))
                    if "provider_calls" in tables
                    else None
                )
            return {"tables": tables, "columns": columns, "data": data, "ledger": ledger_rows}
        finally:
            await engine.dispose()

    asyncio.run(admin(f'CREATE DATABASE "{name}"'))
    try:
        alembic("upgrade", "0008_operations")

        async def seed() -> None:
            # Copy one finished run and its attempts as a pre-ledger database would hold them.
            source = create_async_engine(os.environ["DATABASE_URL"])
            target = create_async_engine(scratch)
            try:
                async with source.connect() as reader, target.begin() as writer:
                    for table, where in SEED.items():
                        rows = await reader.scalars(
                            text(f"SELECT to_jsonb(t)::text FROM {table} AS t WHERE {where}"),
                            {"run": run_id},
                        )
                        for row in rows:
                            await writer.execute(
                                text(
                                    f"INSERT INTO {table} SELECT * FROM "
                                    f"jsonb_populate_record(NULL::{table}, CAST(:row AS jsonb))"
                                ),
                                {"row": row},
                            )
            finally:
                await source.dispose()
                await target.dispose()

        asyncio.run(seed())
        before = asyncio.run(snapshot())
        assert "provider_calls" not in before["tables"]
        assert before["data"]["case_attempts"]

        alembic("upgrade", "head")
        alembic("check")
        upgraded = asyncio.run(snapshot())
        # Nothing is backfilled: historical calls keep the costs their attempts recorded.
        assert upgraded["ledger"] == 0
        assert {"provider_calls", "provider_call_reconciliations"} <= upgraded["tables"]
        assert "lease_token" in upgraded["columns"]
        assert upgraded["data"] == before["data"]

        alembic("downgrade", "0008_operations")
        downgraded = asyncio.run(snapshot())
        assert "provider_calls" not in downgraded["tables"]
        assert "lease_token" not in downgraded["columns"]
        assert downgraded["data"] == before["data"]

        alembic("upgrade", "head")
        assert asyncio.run(snapshot())["data"] == before["data"]
    finally:
        asyncio.run(admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))

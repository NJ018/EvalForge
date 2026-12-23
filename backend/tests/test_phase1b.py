import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from secrets import token_urlsafe
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.accounting.ledger import MESSAGE_OVERHEAD_TOKENS
from backend.app.core.config import Settings
from backend.app.db.models import EvaluationRun
from backend.app.gateway.base import ModelRequest, ModelResponse
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.main import create_app
from backend.app.workers.worker import drain_runs

pytestmark = pytest.mark.skipif(
    os.getenv("EVALFORGE_INTEGRATION") != "1",
    reason="Requires migrated PostgreSQL and Redis",
)
LIVE_MODEL = "openai/synthetic-test-model"


class Workspace:
    def __init__(self, client: TestClient, headers: dict[str, str]) -> None:
        self.client = client
        self.headers = headers
        response = client.post("/api/v1/projects", headers=headers, json={"name": "MVP checks"})
        assert response.status_code == 201
        self.path = f"/api/v1/projects/{response.json()['id']}"

    def post(self, path: str, body: dict[str, Any], expected: int = 201) -> dict[str, Any]:
        response = self.client.post(path, headers=self.headers, json=body)
        assert response.status_code == expected, response.text
        return response.json()

    def target(self, model_id: str = MOCK_MODEL) -> str:
        return self.post(f"{self.path}/targets", {"name": "Target", "model_id": model_id})[
            "revision_id"
        ]

    def dataset(self, **overrides: Any) -> str:
        case = {
            "id": "arithmetic",
            "title": "Arithmetic",
            "input": {"messages": [{"role": "user", "content": "What is 2 + 2?"}]},
            "expected": {"reference_answer": "4"},
            **overrides,
        }
        return self.post(f"{self.path}/datasets", {"name": "Dataset", "jsonl": json.dumps(case)})[
            "version_id"
        ]

    def queue(self, target: str, dataset: str, **options: Any) -> str:
        return self.post(
            f"{self.path}/runs",
            {
                "target_revision_id": target,
                "dataset_version_id": dataset,
                **options,
            },
            202,
        )["id"]

    def detail(self, run_id: str) -> dict[str, Any]:
        response = self.client.get(f"/api/v1/runs/{run_id}", headers=self.headers)
        assert response.status_code == 200, response.text
        return response.json()


@pytest.fixture
def workspace():
    org, other = uuid4(), uuid4()
    token, other_token = token_urlsafe(), token_urlsafe()
    settings = Settings(
        _env_file=None,
        app_env="test",
        dev_organization_tokens={org: token, other: other_token},
        live_model_keys={org: {LIVE_MODEL: "fixture-key"}},
        model_registry={
            org: {
                LIVE_MODEL: {
                    "pricing": {
                        "effective_at": "2026-01-01T00:00:00Z",
                        "input_usd_per_million": 1_000_000,
                        "output_usd_per_million": 0,
                    }
                }
            }
        },
    )
    with TestClient(create_app(settings)) as client:
        yield (
            settings,
            Workspace(client, {"Authorization": f"Bearer {token}"}),
            {"Authorization": f"Bearer {other_token}"},
        )


def test_independent_repeats_and_release_coverage(workspace) -> None:
    settings, project, others = workspace
    target = project.target()
    dataset = project.dataset(severity="critical")
    baseline = project.queue(target, dataset, execution={"repeats_per_case": 2})
    assert asyncio.run(drain_runs(settings))
    result = project.detail(baseline)
    assert result["result"]["verdict"] == "pass"
    assert result["result"]["fully_graded_repeats"] == 2
    assert result["metrics"]["estimated_cost_usd"] == "0"
    assert result["metrics"]["input_tokens"] == 0
    assert [(item["repeat"], item["number"]) for item in result["cases"][0]["attempts"]] == [
        (1, 1),
        (2, 1),
    ]
    candidate = project.queue(
        target,
        dataset,
        execution={"repeats_per_case": 2},
        baseline_run_id=baseline,
    )
    assert asyncio.run(drain_runs(settings))
    compared = project.client.get(f"/api/v1/runs/{candidate}/comparison", headers=project.headers)
    assert compared.status_code == 200, compared.text
    assert compared.json()["baseline_run_id"] == baseline
    assert compared.json()["changed_cases"] == []

    different = project.dataset(severity="critical", expected={"reference_answer": "5"})
    incompatible = project.post(
        f"{project.path}/runs",
        {
            "target_revision_id": target,
            "dataset_version_id": different,
            "baseline_run_id": baseline,
        },
        422,
    )
    assert incompatible["error"]["code"] == "incompatible_baseline"
    failed = project.queue(target, different, release={"minimum_pass_rate": 0})
    missing = project.queue(target, project.dataset(expected={}), release={"minimum_pass_rate": 0})
    assert asyncio.run(drain_runs(settings))
    assert asyncio.run(drain_runs(settings))
    assert project.detail(failed)["result"]["blocked_critical_case_ids"] == ["arithmetic"]
    assert project.detail(failed)["result"]["verdict"] == "blocked"
    assert project.detail(missing)["result"]["fully_graded_repeats"] == 0
    assert project.detail(missing)["result"]["verdict"] == "blocked"

    exported = project.client.get(f"/api/v1/runs/{baseline}/export", headers=project.headers)
    assert exported.status_code == 200
    assert "attachment" in exported.headers["Content-Disposition"]
    assert exported.json()["cases"] == result["cases"]
    assert project.client.get(f"/api/v1/runs/{baseline}/export", headers=others).status_code == 404
    assert (
        project.client.get(
            f"/api/v1/runs/{baseline}/comparison?baseline_run_id={missing}", headers=others
        ).status_code
        == 404
    )


@pytest.mark.parametrize("reports_usage", [True, False])
def test_budget_stops_before_another_repeat_or_judge(workspace, monkeypatch, reports_usage) -> None:
    settings, project, _ = workspace
    calls = []

    class Gateway:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            calls.append(request.model_id)
            return ModelResponse(
                model_id=LIVE_MODEL,
                text="4",
                input_tokens=1 if reports_usage else None,
                output_tokens=1 if reports_usage else None,
            )

    monkeypatch.setattr("backend.app.evaluations.runner.model_gateway", lambda *args: Gateway())
    # Each target call reserves its maximum input cost before dispatch: one token per UTF-8
    # byte plus the message allowance, at 1 USD per input token. The limit covers one call.
    reservation = Decimal(len(b"What is 2 + 2?") + MESSAGE_OVERHEAD_TOKENS)
    run_id = project.queue(
        project.target(LIVE_MODEL),
        project.dataset(),
        execution={"repeats_per_case": 2},
        budget={"max_cost_usd": str(reservation)},
        judge={"model_id": MOCK_MODEL, "rubric": "Match the reference."},
    )
    assert asyncio.run(drain_runs(settings))
    result = project.detail(run_id)
    assert result["status"] == "budget_exhausted"
    assert result["error"]["code"] == (
        "cost_budget_exhausted" if reports_usage else "cost_unavailable"
    )
    assert result["result"]["verdict"] == "blocked"
    assert result["metrics"]["estimated_cost_usd"] == ("1.0" if reports_usage else None)
    assert result["metrics"]["input_tokens"] == (1 if reports_usage else None)
    assert result["cases"][0]["status"] == "skipped"
    # A known 1 USD charge leaves room for the zero-cost mock judge but not for the second
    # repeat's reservation. An unknown charge stops the run before the judge.
    judged = result["cases"][0]["attempt"]["judge_started_at"] is not None
    assert judged == reports_usage
    assert [item["repeat"] for item in result["cases"][0]["attempts"]] == [1]
    assert calls == [LIVE_MODEL]
    ledger = project.client.get(
        f"{project.path}/provider-calls?run_id={run_id}", headers=project.headers
    ).json()
    target = next(item for item in ledger if item["purpose"] == "target")
    assert Decimal(target["reserved_cost_usd"]) == reservation
    assert target["basis"] == "request_estimate"
    if reports_usage:
        assert target["status"] == "settled"
        assert Decimal(target["actual_cost_usd"]) == 1
        judge = next(item for item in ledger if item["purpose"] == "judge")
        assert (judge["status"], judge["actual_cost_usd"]) == ("settled", "0")
        assert len(ledger) == 2
    else:
        # The provider reported no usage, so the charge stays unknown instead of zero.
        assert (target["status"], target["actual_cost_usd"]) == ("unsettled", None)
        assert target["unsettled_reason"] == "usage_unavailable"
        assert len(ledger) == 1


def test_time_budget_survives_recovery(workspace) -> None:
    settings, project, _ = workspace
    run_id = project.queue(project.target(), project.dataset(), budget={"max_duration_seconds": 1})

    async def recover() -> None:
        engine = create_async_engine(settings.database_url.get_secret_value())
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    update(EvaluationRun)
                    .where(EvaluationRun.id == UUID(run_id))
                    .values(
                        status="running",
                        lease_token=uuid4(),
                        started_at=datetime.now(UTC) - timedelta(seconds=5),
                        lease_expires_at=datetime.now(UTC) - timedelta(seconds=1),
                    )
                )
            assert await drain_runs(settings)
        finally:
            await engine.dispose()

    asyncio.run(recover())
    result = project.detail(run_id)
    assert result["status"] == "budget_exhausted"
    assert result["error"]["code"] == "time_budget_exhausted"
    assert result["cases"][0]["attempts"] == []


def test_cancel_queued_and_inflight_work(workspace, monkeypatch) -> None:
    settings, project, others = workspace
    target, dataset = project.target(), project.dataset()
    queued = project.queue(target, dataset)
    assert project.client.post(f"/api/v1/runs/{queued}/cancel", headers=others).status_code == 404
    assert project.post(f"/api/v1/runs/{queued}/cancel", {}, 200)["status"] == "cancelled"
    assert project.post(f"/api/v1/runs/{queued}/cancel", {}, 200)["status"] == "cancelled"
    assert project.detail(queued)["result"]["verdict"] == "blocked"

    running = project.queue(
        target,
        dataset,
        execution={"repeats_per_case": 2},
        judge={
            "model_id": MOCK_MODEL,
            "rubric": "Match the reference.",
        },
    )

    async def scenario() -> None:
        called = asyncio.Event()
        release = asyncio.Event()
        count = 0

        class Gateway:
            async def generate(self, request: ModelRequest) -> ModelResponse:
                nonlocal count
                count += 1
                called.set()
                await release.wait()
                return ModelResponse(model_id=MOCK_MODEL, text="4", input_tokens=0, output_tokens=0)

        monkeypatch.setattr("backend.app.evaluations.runner.model_gateway", lambda *args: Gateway())
        worker = asyncio.create_task(drain_runs(settings))
        try:
            await asyncio.wait_for(called.wait(), 5)
            assert not await drain_runs(settings)
            cancelled = await asyncio.to_thread(
                project.post, f"/api/v1/runs/{running}/cancel", {}, 200
            )
            assert cancelled["status"] == "cancelling"
        finally:
            release.set()
            assert await worker
        assert count == 1

    asyncio.run(scenario())
    result = project.detail(running)
    assert result["status"] == "cancelled"
    assert result["cases"][0]["attempt"]["output"] == "4"
    assert result["cases"][0]["attempt"]["judge_started_at"] is None
    assert result["result"]["verdict"] == "blocked"


def test_expired_lease_recovers_and_fences_late_write(workspace, monkeypatch) -> None:
    settings, project, _ = workspace
    run_id = project.queue(project.target(), project.dataset(), execution={"max_attempts": 2})

    async def scenario() -> None:
        called = asyncio.Event()
        release = asyncio.Event()
        count = 0

        class Gateway:
            async def generate(self, request: ModelRequest) -> ModelResponse:
                nonlocal count
                count += 1
                if count == 1:
                    called.set()
                    await release.wait()
                    return ModelResponse(model_id=MOCK_MODEL, text="late response")
                return ModelResponse(model_id=MOCK_MODEL, text="4")

        monkeypatch.setattr("backend.app.evaluations.runner.model_gateway", lambda *args: Gateway())
        stale_worker = asyncio.create_task(drain_runs(settings))
        engine = create_async_engine(settings.database_url.get_secret_value())
        try:
            await asyncio.wait_for(called.wait(), 5)
            async with engine.begin() as conn:
                await conn.execute(
                    update(EvaluationRun)
                    .where(EvaluationRun.id == UUID(run_id))
                    .values(
                        lease_expires_at=datetime.now(UTC) - timedelta(seconds=1),
                    )
                )
            assert await drain_runs(settings)
        finally:
            release.set()
            assert await stale_worker
            await engine.dispose()
        assert count == 2

    asyncio.run(scenario())
    result = project.detail(run_id)
    first, second = result["cases"][0]["attempts"]
    assert result["result"]["verdict"] == "pass"
    assert first["error"]["code"] == "worker_interrupted"
    assert first["output"] is None
    assert second["output"] == "4"


def test_authoring_drafts_need_explicit_import_and_keep_review_issues(workspace) -> None:
    _, project, others = workspace
    model = {"model_id": MOCK_MODEL}
    target = project.target()
    plan_path = f"{project.path}/drafts/plan"
    payload = {**model, "target_revision_id": target, "objective": "Check arithmetic"}
    plan = project.post(plan_path, payload, 200)
    assert plan["target_type"] == "model"
    assert plan["open_questions"]
    assert project.client.post(plan_path, headers=others, json=payload).status_code == 404
    draft = project.post(f"{project.path}/drafts/cases", {**model, "plan": plan, "count": 2}, 200)
    first, second = draft["cases"]
    assert first["provenance"]["type"] == "synthetic"
    second["input"] = first["input"]
    review = project.post(
        f"{project.path}/drafts/review",
        {
            **model,
            "jsonl": "\n".join(map(json.dumps, draft["cases"])),
            "source_material": "The answer is 4.",
        },
        200,
    )
    assert [item["recommendation"] for item in review["cases"]] == ["accepted", "rejected"]
    catalog = project.client.get(f"{project.path}/evaluation", headers=project.headers).json()
    assert catalog["datasets"] == catalog["runs"] == []


def test_http_retries_require_idempotency_and_reuse_the_repeat_key(workspace, monkeypatch) -> None:
    settings, initial, _ = workspace
    org = next(org for org, models in settings.live_model_keys.items() if LIVE_MODEL in models)
    settings = Settings.model_validate(
        {
            **settings.model_dump(),
            "http_target_endpoints": {
                org: {
                    "safe": {"url": "https://example.test/eval", "supports_idempotency": True},
                    "unsafe": {"url": "https://example.test/plain"},
                }
            },
        }
    )
    keys: dict[str, int] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        key = request.headers["idempotency-key"]
        keys[key] = keys.get(key, 0) + 1
        if keys[key] == 1:
            return httpx2.Response(503)
        return httpx2.Response(
            200,
            headers={"X-Trace-ID": "trace-fixture"},
            stream=httpx2.ByteStream(b'{"response":"4"}'),
        )

    monkeypatch.setattr(
        httpx2, "AsyncClient", partial(httpx2.AsyncClient, transport=httpx2.MockTransport(handler))
    )
    with TestClient(create_app(settings)) as client:
        project = Workspace(client, initial.headers)
        safe = project.post(
            f"{project.path}/targets", {"name": "Safe", "http": {"endpoint_id": "safe"}}
        )
        unsafe = project.post(
            f"{project.path}/targets", {"name": "Unsafe", "http": {"endpoint_id": "unsafe"}}
        )
        dataset = project.dataset()
        denied = project.post(
            f"{project.path}/runs",
            {
                "target_revision_id": unsafe["revision_id"],
                "dataset_version_id": dataset,
                "execution": {"max_attempts": 2},
            },
            422,
        )
        assert denied["error"]["code"] == "http_retries_unavailable"
        run_id = project.queue(
            safe["revision_id"], dataset, execution={"max_attempts": 2, "repeats_per_case": 2}
        )
        assert asyncio.run(drain_runs(settings))
        result = project.detail(run_id)
        assert result["result"]["verdict"] == "pass"
        assert [
            (a["repeat"], a["number"], a["http_status"]) for a in result["cases"][0]["attempts"]
        ] == [
            (1, 1, 503),
            (1, 2, 200),
            (2, 1, 503),
            (2, 2, 200),
        ]
        assert result["cases"][0]["attempt"]["trace_id"] == "trace-fixture"
        assert result["metrics"]["unknown_cost_calls"] == 4
        assert result["metrics"]["estimated_cost_usd"] is None
    assert keys == {f"{run_id}.arithmetic.1": 2, f"{run_id}.arithmetic.2": 2}

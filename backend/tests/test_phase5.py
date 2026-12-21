import asyncio
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.core.config import Settings
from backend.app.gateway.base import GatewayError, ModelResponse
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.main import create_app
from backend.app.workers.worker import apply_retention, dispatch_with_heartbeat

pytestmark = pytest.mark.skipif(
    os.getenv("EVALFORGE_INTEGRATION") != "1",
    reason="Requires disposable PostgreSQL and Redis",
)


@pytest.fixture
def staging():
    org, other_org = uuid4(), uuid4()
    now = datetime.now(UTC)
    credentials = {}
    headers = {}
    for key, role, account in (
        ("operator", "operator", org),
        ("admin-old", "admin", org),
        ("admin-new", "admin", org),
        ("expired", "admin", org),
        ("viewer", "viewer", org),
        ("other", "admin", other_org),
    ):
        token = token_urlsafe(32)
        credentials[key] = {
            "organization_id": account,
            "token": token,
            "role": role,
            "expires_at": now + timedelta(hours=-1 if key == "expired" else 1),
        }
        headers[key] = {"Authorization": f"Bearer {token}"}
    settings = Settings(
        _env_file=None,
        app_env="staging",
        database_url=os.environ["DATABASE_URL"],
        redis_url=os.environ["REDIS_URL"],
        access_credentials=credentials,
        organization_limits={"projects": 2, "active_jobs": 2, "draft_calls_per_minute": 1},
    )
    with TestClient(create_app(settings)) as client:
        yield settings, client, headers


def create_project(client, headers, name="Staging fixture"):
    response = client.post("/api/v1/projects", headers=headers, json={"name": name})
    assert response.status_code == 201, response.text
    return f"/api/v1/projects/{response.json()['id']}"


def create_benchmark(client, project, headers, count=1):
    target = client.post(
        f"{project}/targets", headers=headers, json={"name": "Fixture", "model_id": MOCK_MODEL}
    )
    assert target.status_code == 201, target.text
    cases = [
        {
            "id": f"arithmetic-{index}",
            "title": "Synthetic arithmetic",
            "input": {"messages": [{"role": "user", "content": "What is 2 + 2?"}]},
            "expected": {"reference_answer": "4"},
        }
        for index in range(count)
    ]
    dataset = client.post(
        f"{project}/datasets",
        headers=headers,
        json={"name": "Fixture", "jsonl": "\n".join(map(json.dumps, cases))},
    )
    assert dataset.status_code == 201, dataset.text
    return {
        "target_revision_id": target.json()["revision_id"],
        "dataset_version_id": dataset.json()["version_id"],
    }


def test_staging_authentication_rotation_and_audit(staging) -> None:
    settings, client, headers = staging
    assert client.get("/health/ready").status_code == 200
    assert client.get("/api/v1/projects", headers=headers["expired"]).status_code == 401
    project = create_project(client, headers["operator"])
    assert client.get(project, headers=headers["viewer"]).status_code == 200
    assert client.get(project, headers=headers["other"]).status_code == 404
    assert client.delete(project, headers=headers["operator"]).status_code == 403
    assert client.post(f"{project}/runs", headers=headers["viewer"], json={}).status_code == 403
    assert client.get("/api/v1/operations/audit", headers=headers["operator"]).status_code == 403
    assert client.get("/api/v1/operations/audit", headers=headers["other"]).json() == []
    assert client.get(project, headers=headers["admin-old"]).status_code == 200
    assert client.get(project, headers=headers["admin-new"]).status_code == 200

    retained = {
        key: cred for key, cred in settings.access_credentials.items() if key != "admin-old"
    }
    with TestClient(
        create_app(settings.model_copy(update={"access_credentials": retained}))
    ) as app:
        assert app.get(project, headers=headers["admin-old"]).status_code == 401
        assert app.get(project, headers=headers["admin-new"]).status_code == 200

    events = client.get("/api/v1/operations/audit", headers=headers["admin-new"])
    assert events.status_code == 200, events.text
    assert events.json()[0]["action"] == "project.created"
    assert events.json()[0]["credential_id"] == "operator"
    assert len(events.json()[0]["request_id"]) == 32
    assert headers["operator"]["Authorization"] not in events.text


def test_staging_quotas_under_concurrent_admission_and_delivery(staging) -> None:
    settings, client, headers = staging
    operator = headers["operator"]
    first = create_project(client, operator)
    second = create_project(client, operator)
    excess = client.post("/api/v1/projects", headers=operator, json={"name": "At quota"})
    assert excess.status_code == 429
    first_payload = create_benchmark(client, first, operator, count=24)
    second_payload = create_benchmark(client, second, operator, count=24)

    def submit(index):
        path, payload = (first, first_payload) if index % 2 else (second, second_payload)
        return client.post(f"{path}/runs", headers=operator, json=payload)

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(submit, range(8)))
    assert sorted(response.status_code for response in responses) == [202, 202] + [429] * 6
    run_ids = [response.json()["id"] for response in responses if response.status_code == 202]

    suite = client.post(
        f"{first}/calibration",
        headers=operator,
        json={
            "name": "Labels",
            "examples": [
                {
                    "kind": "point",
                    "id": "arithmetic",
                    "question": "2+2?",
                    "answer": "4",
                    "human_pass": True,
                }
            ],
        },
    )
    assert suite.status_code == 201, suite.text
    calibration = f"{first}/calibration/{suite.json()['id']}/jobs"
    judge = {"judge": {"model_id": MOCK_MODEL, "rubric": "Grade arithmetic accuracy."}}
    assert client.post(calibration, headers=operator, json=judge).status_code == 429

    async def concurrent_dispatch():
        return await asyncio.gather(*(dispatch_with_heartbeat(settings) for _ in range(4)))

    assert sum(asyncio.run(concurrent_dispatch())) == 2
    for run_id in run_ids:
        result = client.get(f"/api/v1/runs/{run_id}", headers=operator).json()
        assert result["status"] == "completed"
        assert len(result["cases"]) == 24
        assert all(
            len(case["attempts"]) == 1 and case["status"] == "pass" for case in result["cases"]
        )

    assert client.post(calibration, headers=operator, json=judge).status_code == 202
    assert asyncio.run(dispatch_with_heartbeat(settings))
    status = client.get("/api/v1/operations/status", headers=headers["admin-new"])
    assert status.status_code == 200, status.text
    assert status.json()["active_evaluations"] == 0
    assert status.json()["active_refinements"] == 0
    assert status.json()["status"] == "ok"

    plan = {
        "model_id": MOCK_MODEL,
        "target_revision_id": first_payload["target_revision_id"],
        "objective": "Check arithmetic.",
    }
    assert client.post(f"{first}/drafts/plan", headers=operator, json=plan).status_code == 200
    limited = client.post(f"{first}/drafts/plan", headers=operator, json=plan)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "draft_quota_reached"


def test_staging_retention_only_purges_idle_project_and_preserves_audit(staging) -> None:
    from backend.app.db.models import Project

    settings, client, headers = staging
    admin = headers["admin-new"]
    path = create_project(client, admin)
    survivor = create_project(client, admin)
    assert client.delete(path, headers=headers["other"]).status_code == 404
    payload = create_benchmark(client, path, admin)
    queued = client.post(f"{path}/runs", headers=admin, json=payload)
    assert queued.status_code == 202
    run = f"/api/v1/runs/{queued.json()['id']}"
    assert client.delete(path, headers=admin).status_code == 409
    future = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    assert (
        client.put(f"{path}/retention", headers=admin, json={"purge_after": future}).status_code
        == 200
    )
    assert client.get(f"{path}/retention", headers=admin).json()["purge_after"] is not None

    async def set_past_deadline() -> None:
        engine = create_async_engine(settings.database_url.get_secret_value())
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    update(Project)
                    .where(Project.id == UUID(path.rsplit("/", 1)[-1]))
                    .values(purge_after=datetime.now(UTC) - timedelta(minutes=1))
                )
        finally:
            await engine.dispose()

    asyncio.run(set_past_deadline())
    assert asyncio.run(apply_retention(settings)) == 0
    blocked = client.post(f"{path}/runs", headers=admin, json=payload)
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "project_retention_due"
    assert client.post(f"{run}/cancel", headers=admin).json()["status"] == "cancelled"
    assert asyncio.run(apply_retention(settings)) == 1
    assert client.get(path, headers=admin).status_code == 404
    assert client.get(run, headers=admin).status_code == 404
    assert client.get(survivor, headers=admin).status_code == 200
    audit = client.get("/api/v1/operations/audit", headers=admin).json()
    assert audit[0]["action"] == "project.expired"
    assert audit[0]["credential_id"] == "maintenance"
    assert client.delete(survivor, headers=admin).status_code == 204
    assert client.get(survivor, headers=admin).status_code == 404


def test_process_termination_recovers_with_provider_retry_in_staging(staging, monkeypatch) -> None:
    settings, client, headers = staging
    admin = headers["admin-new"]
    path = create_project(client, admin)
    payload = create_benchmark(client, path, admin)
    queued = client.post(
        f"{path}/runs", headers=admin, json={**payload, "execution": {"max_attempts": 3}}
    )
    assert queued.status_code == 202, queued.text
    run = f"/api/v1/runs/{queued.json()['id']}"
    child_code = """
import asyncio
from datetime import timedelta
from backend.app.core.config import Settings
from backend.app.evaluations import runner
from backend.app.workers.worker import drain_runs
class SlowModel:
    async def generate(self, request):
        await asyncio.Event().wait()
runner.CASE_LEASE = timedelta(seconds=3)
runner.model_gateway = lambda *args: SlowModel()
asyncio.run(drain_runs(Settings(_env_file=None, app_env='staging')))
"""
    with subprocess.Popen([sys.executable, "-c", child_code]) as worker:
        try:
            deadline = monotonic() + 8
            attempt = None
            while monotonic() < deadline and worker.poll() is None:
                attempt = client.get(run, headers=admin).json()["cases"][0]["attempt"]
                if attempt is not None:
                    break
                sleep(0.05)
            assert attempt is not None and attempt["status"] == "running"
        finally:
            if worker.poll() is None:
                worker.kill()
            worker.wait(timeout=5)
    calls = 0

    class Provider:
        async def generate(self, request):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise GatewayError("provider_transient", "Synthetic provider outage")
            return ModelResponse(model_id=MOCK_MODEL, text="4")

    monkeypatch.setattr("backend.app.evaluations.runner.model_gateway", lambda *args: Provider())
    deadline = monotonic() + 8
    while monotonic() < deadline:
        if asyncio.run(dispatch_with_heartbeat(settings)):
            break
        sleep(0.1)
    result = client.get(run, headers=admin).json()
    attempts = result["cases"][0]["attempts"]
    assert result["result"]["verdict"] == "pass"
    assert [attempt["error"]["code"] if attempt["error"] else None for attempt in attempts] == [
        "worker_interrupted",
        "provider_transient",
        None,
    ]
    assert calls == 2
    observed = client.get("/api/v1/operations/status", headers=admin).json()
    assert observed["recent_target_failures"] == 1
    assert client.delete(path, headers=admin).status_code == 204

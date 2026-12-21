import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_urlsafe
from threading import Thread
from uuid import uuid4

import pytest
from celery.contrib.testing.worker import start_worker
from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend.app.core.config import Settings
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.main import create_app
from backend.app.workers.worker import create_worker

pytestmark = pytest.mark.skipif(
    os.getenv("EVALFORGE_INTEGRATION") != "1",
    reason="Requires a migrated PostgreSQL and Redis test instance",
)


def test_project_is_scoped_and_persists_across_app_restarts() -> None:
    first, second = token_urlsafe(), token_urlsafe()
    settings = Settings(
        app_env="test",
        dev_organization_tokens={uuid4(): first, uuid4(): second},
    )
    first_headers = {"Authorization": f"Bearer {first}"}
    second_headers = {"Authorization": f"Bearer {second}"}
    with TestClient(create_app(settings)) as client:
        assert client.get("/health/ready").status_code == 200
        attempted_scope = "cannot-select-this-organization"
        invalid = client.post(
            "/api/v1/projects",
            headers=first_headers,
            json={"name": "Example", "organization_id": attempted_scope},
        )
        assert invalid.status_code == 422
        assert attempted_scope not in invalid.text
        created = client.post(
            "/api/v1/projects", headers=first_headers, json={"name": "Synthetic benchmark"}
        )
        assert created.status_code == 201, created.text
        project = created.json()

    with TestClient(create_app(settings)) as restarted:
        response = restarted.get(f"/api/v1/projects/{project['id']}", headers=first_headers)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == project
        assert restarted.get("/api/v1/projects", headers=first_headers).json() == [project]
        assert restarted.get("/api/v1/projects", headers=second_headers).json() == []
        hidden = restarted.get(f"/api/v1/projects/{project['id']}", headers=second_headers)
        missing = restarted.get(f"/api/v1/projects/{uuid4()}", headers=second_headers)
        assert hidden.status_code == missing.status_code == 404
        assert hidden.json()["error"]["code"] == missing.json()["error"]["code"]


def test_redis_worker_executes_mock_target() -> None:
    worker = create_worker(Settings(app_env="test", dev_organization_tokens={}))
    queue = f"evalforge-test-{uuid4()}"
    with start_worker(worker, perform_ping_check=False, queues=[queue]):
        result = worker.send_task("evalforge.run_fixture", args=["arithmetic"], queue=queue)
        try:
            assert result.get(timeout=10) == {"model_id": MOCK_MODEL, "text": "4"}
        finally:
            result.forget()


def test_five_case_evaluation_and_frozen_rerun() -> None:
    first, second = token_urlsafe(), token_urlsafe()
    settings = Settings(app_env="test", dev_organization_tokens={uuid4(): first, uuid4(): second})
    headers = {"Authorization": f"Bearer {first}"}
    other_headers = {"Authorization": f"Bearer {second}"}
    fixture = Path(__file__).resolve().parents[2] / "frontend/public/fixtures/five-cases.jsonl"
    jsonl = fixture.read_text(encoding="utf-8")
    without_broker = settings.model_copy(update={"redis_url": SecretStr("redis://127.0.0.1:1/0")})

    with TestClient(create_app(without_broker)) as client:
        project = client.post("/api/v1/projects", headers=headers, json={"name": "Evaluation"})
        assert project.status_code == 201
        project_path = f"/api/v1/projects/{project.json()['id']}"
        target = client.post(
            f"{project_path}/targets",
            headers=headers,
            json={"name": "Fixture", "model_id": MOCK_MODEL},
        )
        assert target.status_code == 201, target.text
        target_data = target.json()

        duplicate = client.post(
            f"{project_path}/datasets",
            headers=headers,
            json={"name": "Duplicate", "jsonl": "\n".join([jsonl.splitlines()[0]] * 2)},
        )
        assert duplicate.status_code == 422
        assert duplicate.json()["error"]["code"] == "duplicate_case_id"
        dataset = client.post(
            f"{project_path}/datasets", headers=headers, json={"name": "Five cases", "jsonl": jsonl}
        )
        assert dataset.status_code == 201, dataset.text
        dataset_data = dataset.json()
        payload = {
            "target_revision_id": target_data["revision_id"],
            "dataset_version_id": dataset_data["version_id"],
            "judge": {"model_id": MOCK_MODEL, "rubric": "Grade against the reference answer."},
        }
        excluded = client.post(f"{project_path}/runs", headers=other_headers, json=payload)
        assert excluded.status_code == 404
        unrelated = client.post("/api/v1/projects", headers=headers, json={"name": "Other project"})
        assert unrelated.status_code == 201
        wrong_project = client.post(
            f"/api/v1/projects/{unrelated.json()['id']}/runs", headers=headers, json=payload
        )
        assert wrong_project.status_code == 404
        submitted = client.post(f"{project_path}/runs", headers=headers, json=payload)
        assert submitted.status_code == 202, submitted.text
        original = submitted.json()
        assert original["status"] == "queued"
        run_path = f"/api/v1/runs/{original['id']}"

        next_target = client.post(
            f"/api/v1/targets/{target_data['target_id']}/revisions",
            headers=headers,
            json={"model_id": MOCK_MODEL},
        )
        assert next_target.status_code == 201, next_target.text
        assert next_target.json()["version"] == 2
        next_dataset = client.post(
            f"/api/v1/datasets/{dataset_data['dataset_id']}/versions",
            headers=headers,
            json={"jsonl": jsonl.replace('"reference_answer":"4"', '"reference_answer":"5"')},
        )
        assert next_dataset.status_code == 201, next_dataset.text
        assert next_dataset.json()["version"] == 2

    worker = create_worker(settings)
    queue = f"evalforge-test-{uuid4()}"
    with (
        TestClient(create_app(settings)) as client,
        start_worker(worker, perform_ping_check=False, queues=[queue]),
    ):
        assert client.get(run_path, headers=other_headers).status_code == 404
        assert client.post(f"{run_path}/rerun", headers=other_headers).status_code == 404
        pending = client.get(run_path, headers=headers).json()
        assert [row["status"] for row in pending["cases"]] == ["pending"] * 5
        dispatch = worker.send_task("evalforge.drain_runs", queue=queue)
        try:
            assert dispatch.get(timeout=10) is True
        finally:
            dispatch.forget()

        detail = client.get(run_path, headers=headers)
        assert detail.status_code == 200, detail.text
        completed = detail.json()
        assert completed["status"] == "completed"
        assert completed["manifest"] == original["manifest"]
        rows = {row["case"]["id"]: row for row in completed["cases"]}
        assert [row["status"] for row in rows.values()] == [
            "pass",
            "fail",
            "error",
            "error",
            "error",
        ]
        arithmetic = rows["arithmetic"]
        assert arithmetic["case"]["expected"]["reference_answer"] == "4"
        assert arithmetic["attempt"]["output"] == "4"
        assert arithmetic["attempt"]["requested_model_id"] == MOCK_MODEL
        assert arithmetic["attempt"]["reported_model_id"] == MOCK_MODEL
        assert arithmetic["grades"][1]["evidence"] == "4"
        assert rows["unknown_prompt"]["attempt"]["error"]["code"] == "mock_fixture_missing"
        assert rows["missing_reference"]["grades"][0]["status"] == "insufficient_evidence"
        invalid = rows["malformed_judgment"]
        assert invalid["attempt"]["status"] == "succeeded"
        assert invalid["grades"][1]["error"]["code"] == "invalid_judge_output"

        repeated = client.post(f"{run_path}/rerun", headers=headers)
        assert repeated.status_code == 202, repeated.text
        rerun = repeated.json()
        assert rerun["id"] != original["id"]
        assert rerun["rerun_of_id"] == original["id"]
        assert rerun["manifest"] == original["manifest"]
        dispatch = worker.send_task("evalforge.drain_runs", queue=queue)
        try:
            assert dispatch.get(timeout=10) is True
        finally:
            dispatch.forget()
        rerun_path = f"/api/v1/runs/{rerun['id']}"
        rerun_detail = client.get(rerun_path, headers=headers).json()
        assert rerun_detail["status"] == "completed"
        assert [row["case"]["id"] for row in rerun_detail["cases"]] == list(rows)
        assert [row["status"] for row in rerun_detail["cases"]] == [
            "pass",
            "fail",
            "error",
            "error",
            "error",
        ]
        assert rerun_detail["cases"][0]["case"]["expected"]["reference_answer"] == "4"


def test_http_evaluation_uses_the_approved_frozen_revision() -> None:
    first_org, other_org = uuid4(), uuid4()
    first_token, other_token = token_urlsafe(), token_urlsafe()
    endpoint_token = token_urlsafe()
    headers = {"Authorization": f"Bearer {first_token}"}
    other_headers = {"Authorization": f"Bearer {other_token}"}
    received = []

    class TargetHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, payload, dict(self.headers)))
            if payload["fixture_id"] == "redirect":
                self.send_response(307)
                self.send_header("Location", "/different-path")
                self.end_headers()
                return
            output = json.dumps({"data": {"answer": "4", "alternative": "5"}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(output)))
            self.end_headers()
            self.wfile.write(output)

    with ThreadingHTTPServer(("127.0.0.1", 0), TargetHandler) as endpoint:
        server = Thread(target=endpoint.serve_forever, daemon=True)
        server.start()
        url = f"http://127.0.0.1:{endpoint.server_port}/evaluate"
        settings = Settings(
            app_env="test",
            dev_organization_tokens={first_org: first_token, other_org: other_token},
            http_target_endpoints={
                first_org: {"sandbox": {"url": url, "bearer_token": endpoint_token}}
            },
        )
        try:
            with TestClient(create_app(settings)) as client:
                project = client.post("/api/v1/projects", headers=headers, json={"name": "HTTP"})
                other = client.post(
                    "/api/v1/projects", headers=other_headers, json={"name": "Other"}
                )
                project_path = f"/api/v1/projects/{project.json()['id']}"
                other_path = f"/api/v1/projects/{other.json()['id']}"
                assert client.get(f"{project_path}/evaluation", headers=headers).json()[
                    "http_endpoint_ids"
                ] == ["sandbox"]
                assert (
                    client.get(f"{other_path}/evaluation", headers=other_headers).json()[
                        "http_endpoint_ids"
                    ]
                    == []
                )
                config = {
                    "endpoint_id": "sandbox",
                    "messages_field": "chat",
                    "case_id_field": "fixture_id",
                    "response_path": "data.answer",
                    "timeout_seconds": 5,
                }
                denied = client.post(
                    f"{other_path}/targets",
                    headers=other_headers,
                    json={"name": "HTTP", "http": config},
                )
                assert denied.status_code == 422
                assert denied.json()["error"]["code"] == "unknown_http_endpoint"
                injected = client.post(
                    f"{project_path}/targets",
                    headers=headers,
                    json={"name": "HTTP", "http": {**config, "url": url}},
                )
                assert injected.status_code == 422
                created = client.post(
                    f"{project_path}/targets",
                    headers=headers,
                    json={"name": "HTTP", "http": config},
                )
                assert created.status_code == 201, created.text
                assert endpoint_token not in created.text
                original = created.json()
                revised = client.post(
                    f"/api/v1/targets/{original['target_id']}/revisions",
                    headers=headers,
                    json={"http": {**config, "response_path": "data.alternative"}},
                )
                assert revised.status_code == 201
                cases = "\n".join(
                    json.dumps(
                        {
                            "id": case_id,
                            "title": "Arithmetic",
                            "input": {"messages": [{"role": "user", "content": "What is 2 + 2?"}]},
                            "expected": {"reference_answer": "4"},
                        }
                    )
                    for case_id in ("arithmetic", "redirect")
                )
                dataset = client.post(
                    f"{project_path}/datasets",
                    headers=headers,
                    json={"name": "HTTP fixture", "jsonl": cases},
                )
                assert dataset.status_code == 201, dataset.text
                first = submit_http_run(client, project_path, headers, original, dataset.json())
                second = submit_http_run(
                    client, project_path, headers, revised.json(), dataset.json()
                )
                repeated = client.post(f"/api/v1/runs/{first['id']}/rerun", headers=headers)
                assert repeated.status_code == 202
                assert repeated.json()["id"] != first["id"]
                assert repeated.json()["manifest"] == first["manifest"]

                run_http_jobs(settings, 3)
                for run, expected_status, expected_text in (
                    (first, "pass", "4"),
                    (second, "fail", "5"),
                    (repeated.json(), "pass", "4"),
                ):
                    detail = client.get(f"/api/v1/runs/{run['id']}", headers=headers)
                    assert detail.status_code == 200, detail.text
                    assert endpoint_token not in detail.text
                    assert detail.json()["status"] == "completed"
                    normal, redirect = detail.json()["cases"]
                    assert normal["status"] == expected_status
                    assert normal["attempt"]["output"] == expected_text
                    assert normal["attempt"]["http_status"] == 200
                    assert normal["attempt"]["requested_model_id"] is None
                    assert redirect["status"] == "error"
                    assert redirect["attempt"]["http_status"] == 307
                    assert redirect["attempt"]["error"]["code"] == "http_target_status"

                compared = client.get(
                    f"/api/v1/runs/{second['id']}/comparison",
                    params={"baseline_run_id": first["id"]},
                    headers=headers,
                )
                assert compared.status_code == 200, compared.text
                assert compared.json()["changed_cases"] == [
                    {
                        "case_id": "arithmetic",
                        "title": "Arithmetic",
                        "baseline_status": "pass",
                        "candidate_status": "fail",
                        "baseline_outputs": ["4"],
                        "candidate_outputs": ["5"],
                    }
                ]

                queued = submit_http_run(client, project_path, headers, original, dataset.json())
                revoked = settings.model_copy(update={"http_target_endpoints": {}})
                run_http_jobs(revoked, 1)
                blocked = client.get(f"/api/v1/runs/{queued['id']}", headers=headers).json()
                assert (
                    blocked["cases"][0]["attempt"]["error"]["code"] == "http_endpoint_unavailable"
                )
                with TestClient(create_app(revoked)) as revoked_client:
                    denied_rerun = revoked_client.post(
                        f"/api/v1/runs/{first['id']}/rerun", headers=headers
                    )
                    assert denied_rerun.status_code == 422
        finally:
            endpoint.shutdown()
            server.join()

    assert len(received) == 6
    assert {path for path, _, _ in received} == {"/evaluate"}
    path, payload, sent_headers = received[0]
    assert payload == {
        "chat": [{"role": "user", "content": "What is 2 + 2?"}],
        "fixture_id": "arithmetic",
    }
    assert sent_headers["Authorization"] == f"Bearer {endpoint_token}"
    assert sent_headers["X-Eval-Run-ID"] == first["id"]
    assert sent_headers["X-Eval-Case-ID"] == "arithmetic"
    assert sent_headers["X-Eval-Repeat"] == sent_headers["X-Eval-Attempt"] == "1"


def submit_http_run(client, project_path, headers, target, dataset):
    response = client.post(
        f"{project_path}/runs",
        headers=headers,
        json={
            "target_revision_id": target["revision_id"],
            "dataset_version_id": dataset["version_id"],
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


def run_http_jobs(settings: Settings, count: int) -> None:
    worker = create_worker(settings)
    queue = f"evalforge-http-test-{uuid4()}"
    with start_worker(worker, perform_ping_check=False, queues=[queue]):
        for _ in range(count):
            dispatch = worker.send_task("evalforge.drain_runs", queue=queue)
            try:
                assert dispatch.get(timeout=10) is True
            finally:
                dispatch.forget()

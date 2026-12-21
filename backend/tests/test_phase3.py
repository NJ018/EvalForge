import asyncio
import json
import os
from functools import partial
from pathlib import Path
from secrets import token_urlsafe
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient

from backend import cli
from backend.app.core.config import Settings
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.main import create_app
from backend.app.workers.worker import drain_runs

pytestmark = pytest.mark.skipif(
    os.getenv("EVALFORGE_INTEGRATION") != "1",
    reason="Requires migrated PostgreSQL and Redis",
)
FIXTURES = Path(__file__).resolve().parents[2] / "frontend/public/fixtures"


@pytest.fixture
def workspace():
    organization, other = uuid4(), uuid4()
    token, other_token = token_urlsafe(), token_urlsafe()
    settings = Settings(
        _env_file=None,
        app_env="test",
        dev_organization_tokens={organization: token, other: other_token},
        http_target_endpoints={
            organization: {
                "report-fixture": {
                    "url": "https://approved.example.test/private-evaluation",
                    "bearer_token": "synthetic-private-target-token",
                }
            }
        },
    )
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(settings)) as client:
        project = client.post(
            "/api/v1/projects", headers=headers, json={"name": "Private eval project"}
        )
        assert project.status_code == 201
        path = f"/api/v1/projects/{project.json()['id']}"
        yield settings, client, path, headers, {"Authorization": f"Bearer {other_token}"}


def submit(client, project, headers, target, dataset, baseline=None):
    response = client.post(
        f"{project}/runs",
        headers=headers,
        json={
            "target_revision_id": target,
            "dataset_version_id": dataset,
            "baseline_run_id": baseline,
        },
    )
    assert response.status_code == 202, response.text
    return f"/api/v1/runs/{response.json()['id']}"


def dataset(client, path, headers, cases: str) -> str:
    imported = client.post(
        f"{path}/datasets",
        headers=headers,
        json={
            "name": "Private dataset",
            "jsonl": cases,
        },
    )
    assert imported.status_code == 201, imported.text
    return imported.json()["version_id"]


def mock_target(client, path, headers) -> str:
    target = client.post(
        f"{path}/targets", headers=headers, json={"name": "Mock", "model_id": MOCK_MODEL}
    )
    assert target.status_code == 201, target.text
    return target.json()["revision_id"]


def test_regressions_match_counts_and_sanitized_reports(workspace, monkeypatch) -> None:
    settings, client, project, headers, others = workspace

    def respond(request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "approved.example.test"
        return httpx2.Response(
            200,
            stream=httpx2.ByteStream(b'{"baseline":"correct","candidate":"private-wrong-answer"}'),
        )

    monkeypatch.setattr(
        httpx2,
        "AsyncClient",
        partial(
            httpx2.AsyncClient,
            transport=httpx2.MockTransport(respond),
        ),
    )
    config = {"endpoint_id": "report-fixture", "response_path": "baseline"}
    original = client.post(
        f"{project}/targets",
        headers=headers,
        json={
            "name": "Confidential target",
            "http": config,
        },
    )
    assert original.status_code == 201, original.text
    revised = client.post(
        f"/api/v1/targets/{original.json()['target_id']}/revisions",
        headers=headers,
        json={
            "http": {**config, "response_path": "candidate"},
        },
    )
    assert revised.status_code == 201, revised.text
    cases = [
        {
            "id": identifier,
            "title": f"Confidential case {identifier}",
            "severity": severity,
            "input": {"messages": [{"role": "user", "content": "private-source-sentence"}]},
            "expected": expected,
        }
        for identifier, severity, expected in [
            ("customer-internal-identity", "critical", {"reference_answer": "correct"}),
            ("confidential-second-case", "standard", {"reference_answer": "correct"}),
            ("reference-defect", "standard", {}),
        ]
    ]
    version = dataset(client, project, headers, "\n".join(map(json.dumps, cases)))
    baseline = submit(client, project, headers, original.json()["revision_id"], version)
    assert asyncio.run(drain_runs(settings))
    candidate = submit(
        client,
        project,
        headers,
        revised.json()["revision_id"],
        version,
        baseline.rsplit("/", 1)[-1],
    )
    assert client.get(f"{candidate}/gate", headers=headers).json()["verdict"] == "pending"
    assert asyncio.run(drain_runs(settings))
    snapshot = client.get(candidate, headers=headers).json()
    comparison = client.get(f"{candidate}/comparison", headers=headers).json()
    regressed = [
        item["case_id"] for item in comparison["changed_cases"] if item["baseline_status"] == "pass"
    ]
    assert regressed == ["customer-internal-identity", "confidential-second-case"]
    result = client.get(f"{candidate}/report", headers=headers)
    assert result.status_code == 200, result.text
    report = result.json()
    assert report["comparison"]["regressed_case_ids"] == regressed
    assert report["comparison"]["new_critical_failure_ids"] == ["customer-internal-identity"]
    assert report["release"] == snapshot["result"]
    assert report["metrics"] == snapshot["metrics"]
    assert report["cases"] == {
        "total": 3,
        "passed": 0,
        "failed": 2,
        "errors": 1,
        "skipped": 0,
        "pending": 0,
        "running": 0,
    }
    assert report["comparison"]["cost_delta_usd"] is None
    groups = {group["category"]: group for group in report["findings"]}
    assert groups["quality"]["affected_case_ids"] == sorted(regressed)
    assert groups["quality"]["hypothesis"] and groups["quality"]["suggested_experiment"]
    assert groups["quality"]["evidence"][0]["attempt"] == 1
    assert groups["dataset"]["affected_case_ids"] == ["reference-defect"]

    review_path = f"{candidate}/cases/{regressed[0]}/review"
    assert (
        client.post(
            review_path,
            headers=headers,
            json={
                "expected_revision": 0,
                "decision": "confirmed",
                "note": "private-reviewer-note",
            },
        ).status_code
        == 200
    )
    for fmt in ("json", "markdown"):
        exported = client.get(f"{candidate}/report/export", headers=headers, params={"format": fmt})
        assert exported.status_code == 200, exported.text
        assert "attachment" in exported.headers["content-disposition"]
        assert "case-001" in exported.text
        for sensitive in (
            "customer-internal-identity",
            "Confidential target",
            "private-evaluation",
            "private-source-sentence",
            "private-wrong-answer",
            "private-reviewer-note",
            "synthetic-private-target-token",
        ):
            assert sensitive not in exported.text
        assert (
            client.get(
                f"{candidate}/report/export", headers=others, params={"format": fmt}
            ).status_code
            == 404
        )
    gate = client.get(f"{candidate}/gate", headers=headers).json()
    assert gate["status"] == "completed" and gate["verdict"] == "blocked"
    assert client.get(f"{candidate}/report", headers=others).status_code == 404
    assert client.get(f"{candidate}/gate", headers=others).status_code == 404
    assert client.get(review_path, headers=others).status_code == 404


def test_trace_findings_link_and_confirmed_drafts_require_explicit_import(workspace) -> None:
    settings, client, project, headers, others = workspace
    target = mock_target(client, project, headers)
    version = dataset(client, project, headers, (FIXTURES / "rag-evidence.jsonl").read_text())
    run = submit(client, project, headers, target, version)
    assert asyncio.run(drain_runs(settings))
    report = client.get(f"{run}/report", headers=headers).json()
    grounding = next(item for item in report["findings"] if item["category"] == "grounding")
    reference = next(item for item in grounding["evidence"] if item["chunk_id"] == "refund-v1")
    case_path = f"{run}/cases/{reference['case_id']}"
    trace_path = f"{case_path}/attempts/{reference['repeat']}/{reference['attempt']}/trace"
    trace = client.get(
        trace_path, headers=headers, params={"revision": reference["trace_revision"]}
    )
    assert trace.status_code == 200
    event = next(item for item in trace.json()["events"] if item["id"] == reference["event_id"])
    assert event["chunks"][0]["id"] == reference["chunk_id"]
    sanitized = client.get(f"{run}/report/export", headers=headers).json()
    assert all(
        item.get("event_id") is None and item.get("chunk_id") is None
        for cluster in sanitized["findings"]
        for item in cluster["evidence"]
    )

    draft_path = f"{case_path}/regression-draft"
    review_path = f"{case_path}/review"
    assert client.get(review_path, headers=headers).json() is None
    assert (
        client.post(draft_path, headers=headers, json={"expected_revision": 1}).status_code == 409
    )
    assert (
        client.post(
            review_path, headers=others, json={"expected_revision": 0, "decision": "confirmed"}
        ).status_code
        == 404
    )
    rejected = client.post(
        f"{run}/cases/rag_grounded/review",
        headers=headers,
        json={"expected_revision": 0, "decision": "confirmed"},
    )
    assert rejected.status_code == 409
    decision = client.post(
        review_path,
        headers=headers,
        json={
            "expected_revision": 0,
            "decision": "confirmed",
            "note": "Reviewed the retrieved policy passage.",
        },
    )
    assert decision.status_code == 200, decision.text
    assert decision.json()["evidence_revisions"][0]["revision"] == reference["trace_revision"]
    stale = client.post(
        review_path, headers=headers, json={"expected_revision": 0, "decision": "dismissed"}
    )
    assert stale.status_code == 409
    drafted = client.post(draft_path, headers=headers, json={"expected_revision": 1})
    assert drafted.status_code == 200, drafted.text
    payload = drafted.json()
    case = payload["regression_draft"]
    assert case["id"].startswith("reg-")
    assert case["regression_source"] == {"run_id": run.rsplit("/", 1)[-1], "case_id": "rag_ignored"}
    assert client.post(draft_path, headers=others, json={"expected_revision": 2}).status_code == 404
    assert (
        client.post(
            draft_path,
            headers=headers,
            json={
                "expected_revision": 2,
                "jsonl": json.dumps({**case, "id": "replacement-id"}),
            },
        ).status_code
        == 422
    )
    edited = client.post(
        draft_path,
        headers=headers,
        json={
            "expected_revision": 2,
            "jsonl": json.dumps({**case, "title": "Reviewed regression"}),
        },
    )
    assert edited.status_code == 200, edited.text
    persisted = client.get(review_path, headers=headers).json()
    assert (
        persisted["revision"] == 3
        and persisted["regression_draft"]["title"] == "Reviewed regression"
    )
    catalog = client.get(f"{project}/evaluation", headers=headers).json()
    assert len(catalog["datasets"]) == 1
    dataset(client, project, headers, json.dumps(persisted["regression_draft"]))


def test_cli_uses_real_api_gate_status(workspace, monkeypatch, tmp_path, capsys) -> None:
    settings, client, project, headers, _ = workspace
    target = mock_target(client, project, headers)
    version = dataset(
        client,
        project,
        headers,
        json.dumps(
            {
                "id": "arithmetic",
                "title": "Arithmetic",
                "input": {"messages": [{"role": "user", "content": "What is 2 + 2?"}]},
                "expected": {"reference_answer": "4"},
            }
        ),
    )
    failing_version = dataset(
        client,
        project,
        headers,
        json.dumps(
            {
                "id": "arithmetic",
                "title": "Regression",
                "input": {"messages": [{"role": "user", "content": "What is 2 + 2?"}]},
                "expected": {"reference_answer": "5"},
            }
        ),
    )
    spec = tmp_path / "run.json"
    spec.write_text(json.dumps({"target_revision_id": target, "dataset_version_id": version}))
    project_id = UUID(project.rsplit("/", 1)[-1])
    monkeypatch.setenv("EVALFORGE_TOKEN", headers["Authorization"].removeprefix("Bearer "))

    def send(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            asyncio.run(drain_runs(settings))
        response = client.request(
            request.method,
            request.url.path,
            headers={
                "Authorization": request.headers["Authorization"],
            },
            json=json.loads(request.content) if request.content else None,
        )
        return httpx2.Response(response.status_code, content=response.content)

    monkeypatch.setattr(
        cli.httpx2, "Client", partial(httpx2.Client, transport=httpx2.MockTransport(send))
    )
    assert cli.main(["run", "--project-id", str(project_id), "--spec", str(spec)]) == 0
    assert json.loads(capsys.readouterr().out)["outcome"] == "passed"
    spec.write_text(
        json.dumps({"target_revision_id": target, "dataset_version_id": failing_version})
    )
    assert cli.main(["run", "--project-id", str(project_id), "--spec", str(spec)]) == 1
    assert json.loads(capsys.readouterr().out)["outcome"] == "blocked"
    cancelled = submit(client, project, headers, target, version)
    client.post(f"{cancelled}/cancel", headers=headers)
    assert cli.main(["wait", "--run-id", cancelled.rsplit("/", 1)[-1]]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "cancelled"

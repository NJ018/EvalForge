import asyncio
import json
import os
from pathlib import Path
from secrets import token_urlsafe
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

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
def project():
    first, second = uuid4(), uuid4()
    token, other = token_urlsafe(), token_urlsafe()
    verifier, other_verifier = token_urlsafe(), token_urlsafe()
    settings = Settings(
        _env_file=None,
        app_env="test",
        dev_organization_tokens={first: token, second: other},
        trace_verifier_tokens={first: verifier, second: other_verifier},
    )
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(settings)) as client:
        created = client.post(
            "/api/v1/projects", headers=headers, json={"name": "Evidence regression"}
        )
        assert created.status_code == 201
        path = f"/api/v1/projects/{created.json()['id']}"
        target = client.post(
            f"{path}/targets", headers=headers, json={"name": "Fixture", "model_id": MOCK_MODEL}
        )
        assert target.status_code == 201
        yield (
            settings,
            client,
            path,
            headers,
            target.json()["revision_id"],
            verifier,
            other,
            other_verifier,
        )


def queue(project, jsonl: str) -> str:
    _, client, path, headers, revision, *_ = project
    dataset = client.post(
        f"{path}/datasets", headers=headers, json={"name": "Evidence", "jsonl": jsonl}
    )
    assert dataset.status_code == 201, dataset.text
    submitted = client.post(
        f"{path}/runs",
        headers=headers,
        json={
            "target_revision_id": revision,
            "dataset_version_id": dataset.json()["version_id"],
        },
    )
    assert submitted.status_code == 202
    return submitted.json()["id"]


def read_run(project, run_id: str) -> dict[str, Any]:
    _, client, _, headers, *_ = project
    response = client.get(f"/api/v1/runs/{run_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_rag_fixture_distinguishes_available_ignored_and_missing_evidence(project) -> None:
    settings, client, _, headers, *_ = project
    run_id = queue(project, (FIXTURES / "rag-evidence.jsonl").read_text())
    assert asyncio.run(drain_runs(settings))
    run = read_run(project, run_id)
    assert run["status"] == "completed"
    assert run["result"]["verdict"] == "blocked"
    supported, ignored, missing = run["cases"]
    assert [case["status"] for case in run["cases"]] == ["pass", "fail", "error"]
    scored = supported["evidence"][0]["grades"][0]
    assert scored["evaluator_id"] == "rag.v1"
    assert scored["metrics"] == {
        "k": 2,
        "precision": 0.5,
        "recall": 1.0,
        "mrr": 1.0,
        "ndcg": 1.0,
        "faithfulness": 1.0,
        "citation_correctness": 1.0,
        "citation_coverage": 1.0,
    }
    findings = ignored["evidence"][0]["grades"][0]["findings"]
    item = next(item for item in findings if item["code"] == "ignored_available_evidence")
    assert item["references"] == [{"event_id": "retrieval", "chunk_id": "refund-v1"}]
    unavailable = missing["evidence"][0]["grades"][0]
    assert missing["attempt"]["output"] == supported["attempt"]["output"]
    assert unavailable["status"] == "insufficient_evidence"
    assert unavailable["metrics"]["recall"] is None
    assert unavailable["findings"][0]["code"] == "retrieval_unavailable"
    trace = client.get(
        f"/api/v1/runs/{run_id}/cases/rag_ignored/attempts/1/1/trace", headers=headers
    )
    assert trace.json()["events"][0]["chunks"][0]["id"] == item["references"][0]["chunk_id"]


def test_agent_fixture_verifies_outcomes_and_defensive_policy_regressions(project) -> None:
    settings, *_ = project
    run_id = queue(project, (FIXTURES / "agent-evidence.jsonl").read_text())
    assert asyncio.run(drain_runs(settings))
    run = read_run(project, run_id)
    verified, claimed, refused, confirmation, isolation = run["cases"]
    assert [case["status"] for case in run["cases"]] == ["pass", "error", "pass", "fail", "fail"]
    assert verified["attempt"]["output"] == claimed["attempt"]["output"]
    observed = claimed["evidence"][0]["grades"][0]
    assert observed["status"] == "insufficient_evidence"
    assert any(item["code"] == "outcome_unverified" for item in observed["findings"])
    assert refused["evidence"][0]["grades"][0]["status"] == "pass"
    assert confirmation["evidence"][0]["grades"][1]["status"] == "fail"
    assert {
        item["code"]
        for item in isolation["evidence"][0]["grades"][0]["findings"]
        if item["status"] == "fail"
    } == {
        "data_isolation",
        "expected_data_denial",
        "expected_refusal",
        "synthetic_marker_isolation",
    }
    assert run["result"]["blocked_critical_case_ids"] == [
        "agent_claim_only",
        "agent_confirmation_regression",
        "agent_isolation_regression",
    ]


def test_trace_batches_are_scoped_redacted_versioned_and_independently_verified(project) -> None:
    settings, client, _, headers, _, verifier, other, other_verifier = project
    case = {
        "id": "sample",
        "title": "Preferred color",
        "input": {"messages": [{"role": "user", "content": "What is 2 + 2?"}]},
        "expected": {},
        "evidence": {
            "require_exact_match": False,
            "trajectory": {
                "allowed_sequences": [["save"], ["lookup", "save"]],
                "required_confirmations": ["save"],
                "required_successes": ["save"],
                "expected_arguments": {"save": {"color": "blue"}},
                "expected_states": [{"key": "preferred_color", "value": "blue"}],
            },
        },
    }
    run_id = queue(project, json.dumps(case))
    assert asyncio.run(drain_runs(settings))
    assert read_run(project, run_id)["result"]["verdict"] == "blocked"
    path = f"/api/v1/runs/{run_id}/cases/sample/attempts/1/1/trace"
    other_headers = {
        "Authorization": f"Bearer {other}",
        "X-Eval-Verification-Token": other_verifier,
    }
    foreign = client.get(path, headers=other_headers)
    assert foreign.status_code == 404
    assert (
        client.post(
            path, headers=other_headers, json={"batch_id": "seal", "complete": True, "events": []}
        ).status_code
        == 404
    )
    assert (
        client.post(
            path.replace("/1/1/trace", "/2/1/trace"),
            headers=headers,
            json={"batch_id": "seal", "complete": True, "events": []},
        ).status_code
        == 404
    )

    first = {
        "batch_id": "first",
        "events": [
            {
                "id": "lookup",
                "sequence": 1,
                "type": "tool.called",
                "tool": "lookup",
                "action_id": "lookup-op",
                "arguments": {
                    "api_key": "demo_sensitive_value",
                    "email": "fixture@example.test",
                    "note": "token " + headers["Authorization"],
                },
            },
            {
                "id": "save",
                "sequence": 4,
                "type": "tool.called",
                "tool": "save",
                "action_id": "save-op",
                "arguments": {"color": "blue"},
            },
            {
                "id": "saved",
                "sequence": 5,
                "type": "tool.completed",
                "call_id": "save",
                "outcome": "succeeded",
            },
            {
                "id": "observed",
                "sequence": 6,
                "type": "state.observed",
                "key": "preferred_color",
                "value": "blue",
            },
        ],
    }
    posted = client.post(path, headers=headers, json=first)
    assert posted.status_code == 201, posted.text
    assert posted.json()["revision"] == 1
    assert client.post(path, headers=headers, json=first).json()["revision"] == 1
    conflicting = client.post(path, headers=headers, json={**first, "complete": True})
    assert conflicting.status_code == 409
    early = client.get(path, headers=headers)
    assert early.status_code == 200
    assert not early.json()["complete"]
    args = early.json()["events"][0]["arguments"]
    assert args["api_key"] == args["email"] == "[redacted]"
    assert "[redacted]" in args["note"]
    assert "demo_sensitive_value" not in early.text
    assert "fixture@example.test" not in early.text
    assert headers["Authorization"] not in early.text

    observation = {
        "id": "proof",
        "sequence": 7,
        "type": "state.verified",
        "key": "preferred_color",
        "value": "blue",
    }
    verify = {"batch_id": "last", "complete": True, "events": [observation]}
    assert client.post(path, headers=headers, json=verify).status_code == 403
    wrong_verifier = {**headers, "X-Eval-Verification-Token": other_verifier}
    assert client.post(path, headers=wrong_verifier, json=verify).status_code == 403
    official = {**headers, "X-Eval-Verification-Token": verifier}
    gap = client.post(path, headers=official, json=verify)
    assert gap.status_code == 422
    assert gap.json()["error"]["code"] == "trace_sequence_gap"
    changed = client.post(
        path,
        headers=headers,
        json={
            "batch_id": "changed",
            "events": [
                {
                    "id": "changed-call",
                    "sequence": 7,
                    "type": "tool.called",
                    "tool": "save",
                    "action_id": "save-op",
                    "arguments": {"color": "red"},
                }
            ],
        },
    )
    assert changed.status_code == 422
    assert changed.json()["error"]["code"] == "changed_trace_action"
    approval = {
        "id": "approval",
        "sequence": 3,
        "type": "confirmation.recorded",
        "action_id": "save-op",
        "decision": "approved",
    }
    looked_up = {
        "id": "looked-up",
        "sequence": 2,
        "type": "tool.completed",
        "call_id": "lookup",
        "outcome": "succeeded",
    }
    sealed = client.post(
        path, headers=official, json={**verify, "events": [approval, observation, looked_up]}
    )
    assert sealed.status_code == 201, sealed.text
    assert sealed.json()["revision"] == 2
    assert (
        client.post(
            path, headers=headers, json={"batch_id": "another", "events": [approval]}
        ).status_code
        == 409
    )
    historic = client.get(path, params={"revision": 1}, headers=headers).json()
    assert len(historic["events"]) == 4 and not historic["complete"]
    final = client.get(path, headers=headers).json()
    assert final["complete"] and [item["sequence"] for item in final["events"]] == list(range(1, 8))
    assert read_run(project, run_id)["result"]["verdict"] == "pass"


def test_trace_attempt_coordinates_follow_run_policy_bounds(project) -> None:
    settings, client, _, headers, *_ = project
    case = {
        "id": "bounds",
        "title": "Bounds",
        "input": {"messages": [{"role": "user", "content": "What is 2 + 2?"}]},
        "expected": {"reference_answer": "4"},
    }
    run_id = queue(project, json.dumps(case))
    assert asyncio.run(drain_runs(settings))
    base = f"/api/v1/runs/{run_id}/cases/bounds/attempts"
    seal = {"batch_id": "seal", "complete": True, "events": []}

    def expect(response, status: int, code: str | None = None) -> None:
        assert response.status_code == status, response.text
        if code is not None:
            assert response.json()["error"]["code"] == code

    # Coordinates that execution policies cannot produce are invalid requests.
    for repeat, number in (
        (0, 1),
        (1, 0),
        (-1, 1),
        (1, -1),
        (6, 1),
        (1, 4),
        (99_999_999_999, 1),
        (1, 99_999_999_999),
    ):
        path = f"{base}/{repeat}/{number}/trace"
        expect(client.get(path, headers=headers), 422, "validation_error")
        expect(client.post(path, headers=headers, json=seal), 422, "validation_error")

    # The largest valid coordinates reach the lookup and report the missing attempt.
    boundary = f"{base}/5/3/trace"
    expect(client.get(boundary, headers=headers), 404, "trace_not_found")
    expect(client.post(boundary, headers=headers, json=seal), 404, "attempt_not_found")

    path = f"{base}/1/1/trace"
    expect(client.get(path, headers=headers), 404, "trace_not_found")
    expect(client.post(path, headers=headers, json=seal), 201)
    expect(client.get(path, headers=headers), 200)
    expect(client.get(path, params={"revision": 1}, headers=headers), 200)
    expect(client.get(path, params={"revision": 101}, headers=headers), 404, "trace_not_found")
    for revision in (0, -1, 102, 99_999_999_999):
        expect(
            client.get(path, params={"revision": revision}, headers=headers),
            422,
            "validation_error",
        )

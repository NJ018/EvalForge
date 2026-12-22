import asyncio
import json
import os
from decimal import Decimal
from secrets import token_urlsafe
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
LIVE_FIXTURE = "openai/refinement-fixture"
DEV_INPUT = "Return the color code for the synthetic development card."
HOLDOUT_INPUT = "Return the color code for the synthetic validation card."


@pytest.fixture
def workspace():
    org, other = uuid4(), uuid4()
    token, other_token = token_urlsafe(), token_urlsafe()
    settings = Settings(
        _env_file=None,
        app_env="test",
        dev_organization_tokens={org: token, other: other_token},
        live_model_keys={org: {LIVE_FIXTURE: "synthetic-budget-key"}},
        model_registry={
            org: {
                LIVE_FIXTURE: {
                    "max_context_tokens": 100_000,
                    "pricing": {
                        "effective_at": "2026-01-01T00:00:00Z",
                        "input_usd_per_million": 1_000_000,
                        "output_usd_per_million": 1_000_000,
                    },
                }
            }
        },
    )
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(settings)) as client:
        created = client.post(
            "/api/v1/projects", headers=headers, json={"name": "Refinement fixtures"}
        )
        assert created.status_code == 201
        yield (
            settings,
            client,
            f"/api/v1/projects/{created.json()['id']}",
            headers,
            {
                "Authorization": f"Bearer {other_token}",
            },
        )


def test_calibration_reproduces_agreement_and_measures_swapped_position_bias(workspace) -> None:
    settings, client, path, headers, others = workspace
    payload = {
        "name": "Independent reviewer labels",
        "examples": [
            {
                "kind": "point",
                "id": "positive",
                "question": "What is 2 + 2?",
                "reference": "4",
                "answer": "4",
                "human_pass": True,
                "human_score": 1,
            },
            {
                "kind": "point",
                "id": "reviewer-disagrees",
                "question": "What is 2 + 2?",
                "reference": "4",
                "answer": "4",
                "human_pass": False,
                "human_score": 0,
            },
            {
                "kind": "pair",
                "id": "clear-winner",
                "question": "What is 2 + 2?",
                "reference": "4",
                "left_answer": "4",
                "right_answer": "5",
                "human_preference": "left",
            },
            {
                "kind": "pair",
                "id": "ambiguous-pair",
                "question": "Which response fits the synthetic style?",
                "left_answer": "Good day.",
                "right_answer": "Hello.",
                "human_preference": "tie",
            },
        ],
    }
    suite = client.post(f"{path}/calibration", headers=headers, json=payload)
    assert suite.status_code == 201, suite.text
    suite_path = f"{path}/calibration/{suite.json()['id']}/jobs"
    judge = {
        "model_id": MOCK_MODEL,
        "rubric": "Check the supplied reference and case instructions.",
    }
    first = client.post(suite_path, headers=headers, json={"judge": judge})
    assert first.status_code == 202, first.text
    assert first.json()["status"] == "queued"
    assert client.get(suite_path, headers=others).status_code == 404
    assert asyncio.run(drain_runs(settings))
    result = client.get(f"{suite_path}/{first.json()['id']}", headers=headers).json()
    assert result["status"] == "completed", result
    assert result["judge"] == {**judge, "pass_threshold": 0.7}
    assert result["agreement"]["pointwise_agreement"] == 0.5
    assert result["agreement"]["mean_absolute_error"] == 0.5
    assert result["agreement"]["cohen_kappa"] == 0
    assert result["agreement"]["pairwise_agreement"] == 0.5
    assert result["agreement"]["swap_disagreement"] == 0.5
    assert result["agreement"]["first_position_preference"] == 0.75
    assert result["agreement"]["disagreement_ids"] == ["reviewer-disagrees", "ambiguous-pair"]
    orders = result["observations"][3]["orders"]
    assert {item["first"] for item in orders} == {"left", "right"}
    assert all(item["first"] == item["preference"] for item in orders)
    changed = client.post(
        suite_path,
        headers=headers,
        json={
            "judge": {**judge, "rubric": "A separate rubric revision."},
        },
    )
    assert changed.status_code == 202
    assert asyncio.run(drain_runs(settings))
    results = client.get(suite_path, headers=headers).json()
    assert len(results) == 2
    assert results[0]["judge"]["rubric"] != results[1]["judge"]["rubric"]
    assert results[0]["agreement"] == results[1]["agreement"]


def dataset(client, path, headers, case_id, split, text, answer, behavior=None):
    response = client.post(
        f"{path}/datasets",
        headers=headers,
        json={
            "name": split,
            "jsonl": json.dumps(
                {
                    "id": case_id,
                    "title": "Synthetic color card",
                    "split": split,
                    "input": {"messages": [{"role": "user", "content": text}]},
                    "expected": {"reference_answer": answer, "behavior": behavior or []},
                }
            ),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["version_id"]


def test_optimizer_freezes_development_choice_and_requires_approval(workspace, monkeypatch) -> None:
    settings, client, path, headers, others = workspace
    target = client.post(
        f"{path}/targets",
        headers=headers,
        json={
            "name": "Color card",
            "model_id": MOCK_MODEL,
            "system_prompt": "Answer the fixture question.",
            "constraints": ["Use the synthetic color vocabulary."],
        },
    )
    assert target.status_code == 201, target.text
    revision = target.json()
    dev = dataset(client, path, headers, "development_card", "development", DEV_INPUT, "blue")
    hold = dataset(
        client,
        path,
        headers,
        "held_card",
        "held_out",
        HOLDOUT_INPUT,
        "green",
        ["HELDOUT_REFERENCE_CANARY"],
    )
    overlapping = dataset(client, path, headers, "duplicate_input", "held_out", DEV_INPUT, "blue")
    blocked = client.post(
        f"{path}/runs",
        headers=headers,
        json={
            "target_revision_id": revision["revision_id"],
            "dataset_version_id": hold,
        },
    )
    assert blocked.status_code == 422
    baseline = client.post(
        f"{path}/runs",
        headers=headers,
        json={
            "target_revision_id": revision["revision_id"],
            "dataset_version_id": dev,
        },
    )
    assert baseline.status_code == 202
    assert asyncio.run(drain_runs(settings))
    baseline_id = baseline.json()["id"]
    payload = {
        "development_run_id": baseline_id,
        "held_out_version_id": hold,
        "failure_case_ids": ["development_card"],
        "optimizer_model_id": MOCK_MODEL,
        "max_rounds": 1,
        "max_candidates": 1,
        "max_cost_usd": "0.0001",
    }
    studies = f"{path}/optimization"
    overlap = client.post(
        studies, headers=headers, json={**payload, "held_out_version_id": overlapping}
    )
    assert overlap.status_code == 422, overlap.text
    assert overlap.json()["error"]["code"] == "dataset_split_overlap"
    unaffordable = client.post(
        studies, headers=headers, json={**payload, "optimizer_model_id": LIVE_FIXTURE}
    )
    assert unaffordable.status_code == 422, unaffordable.text
    assert unaffordable.json()["error"]["code"] == "refinement_budget_insufficient"
    created = client.post(studies, headers=headers, json=payload)
    assert created.status_code == 201, created.text
    study_path = f"{studies}/{created.json()['id']}"
    assert client.get(study_path, headers=others).status_code == 404
    assert client.post(f"{study_path}/held-out", headers=headers).status_code == 409

    from backend.app.refinement import worker

    original = worker.generate_prompts
    seen = []

    async def audited(settings, org, config, target, source, previous, iteration):
        serialized = json.dumps({"source": source, "previous": previous})
        seen.append(source)
        assert "HELDOUT_REFERENCE_CANARY" not in serialized and HOLDOUT_INPUT not in serialized
        assert [case["case_id"] for case in source] == ["development_card"]
        return await original(settings, org, config, target, source, previous, iteration)

    monkeypatch.setattr(worker, "generate_prompts", audited)
    first = client.post(f"{study_path}/rounds", headers=headers, json={"count": 1})
    assert first.status_code == 202, first.text
    duplicate = client.post(f"{study_path}/rounds", headers=headers, json={"count": 1})
    assert duplicate.status_code == 409
    assert asyncio.run(drain_runs(settings))
    candidates = client.get(study_path, headers=headers).json()["candidates"]
    assert len(seen) == len(candidates) == 1
    candidate = candidates[0]
    assert "+Return the canonical fixture code." in candidate["diff"]
    assert (
        client.post(f"{study_path}/rounds", headers=headers, json={"count": 1}).status_code == 409
    )

    select = {"candidate_id": candidate["id"], "note": "The candidate fixes the development error."}
    assert client.post(f"{study_path}/select", headers=headers, json=select).status_code == 409
    evaluated = client.post(f"{study_path}/candidates/{candidate['id']}/evaluate", headers=headers)
    assert evaluated.status_code == 202, evaluated.text
    assert asyncio.run(drain_runs(settings))
    picked = client.post(f"{study_path}/select", headers=headers, json=select)
    assert picked.status_code == 200, picked.text
    assert picked.json()["selection"]["development"]["improvements"] == ["development_card"]
    assert "HELDOUT_REFERENCE_CANARY" not in picked.text
    assert (
        client.post(f"{study_path}/rounds", headers=headers, json={"count": 1}).status_code == 409
    )
    assert client.post(f"{study_path}/promote", headers=headers).status_code == 409
    held = client.post(f"{study_path}/held-out", headers=headers)
    assert held.status_code == 202, held.text
    again = client.post(f"{study_path}/held-out", headers=headers)
    assert again.json()["held_out_candidate"]["id"] == held.json()["held_out_candidate"]["id"]
    copied = dataset(client, path, headers, "different_id", "held_out", HOLDOUT_INPUT, "green")
    reused = client.post(studies, headers=headers, json={**payload, "held_out_version_id": copied})
    assert reused.status_code == 409, reused.text
    assert reused.json()["error"]["code"] == "held_out_already_used"
    assert asyncio.run(drain_runs(settings))
    assert asyncio.run(drain_runs(settings))
    checked = client.get(study_path, headers=headers).json()
    assert checked["held_out_comparison"]["improvements"] == ["held_card"]
    assert checked["held_out_comparison"]["baseline"]["pass_rate"] == 0
    assert checked["held_out_comparison"]["candidate"]["pass_rate"] == 1
    assert checked["held_out_comparison"]["candidate"]["metrics"]["estimated_cost_usd"] == "0"
    trial_id = checked["held_out_candidate"]["id"]
    assert client.post(f"/api/v1/runs/{trial_id}/rerun", headers=headers).status_code == 409
    approved = client.post(
        f"{study_path}/approve", headers=headers, json={"note": "Reviewed held-out results."}
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["approval"]["held_out"]["candidate"]["id"] == trial_id
    promoted = client.post(f"{study_path}/promote", headers=headers)
    assert promoted.status_code == 201, promoted.text
    assert promoted.json()["version"] == 2
    assert promoted.json()["system_prompt"] == candidate["prompt"]
    assert promoted.json()["constraints"] == revision["constraints"]
    assert client.post(f"{study_path}/promote", headers=headers).json() == promoted.json()
    assert client.delete(path, headers=headers).status_code == 204
    assert client.get(study_path, headers=headers).status_code == 404
    assert client.get(f"/api/v1/runs/{trial_id}", headers=headers).status_code == 404


def test_trial_reservations_report_budget_errors_at_their_limits(workspace, monkeypatch) -> None:
    settings, client, path, headers, _ = workspace
    target = client.post(
        f"{path}/targets",
        headers=headers,
        json={"name": "Color card", "model_id": MOCK_MODEL, "system_prompt": "Answer briefly."},
    )
    assert target.status_code == 201, target.text
    dev = dataset(client, path, headers, "development_card", "development", DEV_INPUT, "blue")
    hold = dataset(client, path, headers, "held_card", "held_out", HOLDOUT_INPUT, "green")
    baseline = client.post(
        f"{path}/runs",
        headers=headers,
        json={"target_revision_id": target.json()["revision_id"], "dataset_version_id": dev},
    )
    assert baseline.status_code == 202, baseline.text
    assert asyncio.run(drain_runs(settings))
    created = client.post(
        f"{path}/optimization",
        headers=headers,
        json={
            "development_run_id": baseline.json()["id"],
            "held_out_version_id": hold,
            "failure_case_ids": ["development_card"],
            "optimizer_model_id": MOCK_MODEL,
            "max_rounds": 1,
            "max_candidates": 1,
            "max_cost_usd": "0.0001",
        },
    )
    assert created.status_code == 201, created.text
    study_path = f"{path}/optimization/{created.json()['id']}"
    round_started = client.post(f"{study_path}/rounds", headers=headers, json={"count": 1})
    assert round_started.status_code == 202, round_started.text
    assert asyncio.run(drain_runs(settings))
    candidate = client.get(study_path, headers=headers).json()["candidates"][0]

    # Mock calls cost nothing, so the study keeps its whole 0.0001 USD for reservations.
    from backend.app.api import refinement

    reservation = {"usd": Decimal(0)}
    monkeypatch.setattr(refinement, "reserve_run", lambda *_: reservation["usd"])

    def submit(url: str, usd: str):
        reservation["usd"] = Decimal(usd)
        return client.post(url, headers=headers)

    def run_budget(run_id: str) -> Decimal:
        run = client.get(f"/api/v1/runs/{run_id}", headers=headers).json()
        return Decimal(run["manifest"]["budget"]["max_cost_usd"])

    evaluate = f"{study_path}/candidates/{candidate['id']}/evaluate"
    # 30000 USD exceeds the run budget model's cap and previously returned HTTP 500.
    for usd in ("30000", "0.00010001", "0.000100001"):
        rejected = submit(evaluate, usd)
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["error"]["code"] == "refinement_budget_insufficient"
    # Rounded up to eight decimal places, this uses exactly the remaining budget.
    accepted = submit(evaluate, "0.000099991")
    assert accepted.status_code == 202, accepted.text
    trial = accepted.json()["candidates"][0]["development"]["id"]
    assert run_budget(trial) == Decimal("0.0001")
    assert asyncio.run(drain_runs(settings))
    selected = client.post(
        f"{study_path}/select",
        headers=headers,
        json={"candidate_id": candidate["id"], "note": "Fixes the development case."},
    )
    assert selected.status_code == 200, selected.text

    held_out = f"{study_path}/held-out"
    # The held-out comparison reserves the estimate twice, once per run.
    for usd in ("30000", "0.000050001", "0.00005001"):
        rejected = submit(held_out, usd)
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["error"]["code"] == "refinement_budget_insufficient"
    accepted = submit(held_out, "0.0000499991")
    assert accepted.status_code == 202, accepted.text
    for key in ("held_out_baseline", "held_out_candidate"):
        assert run_budget(accepted.json()[key]["id"]) == Decimal("0.00005")
    # Finish both queued runs so later tests drain only their own work.
    assert asyncio.run(drain_runs(settings))
    assert asyncio.run(drain_runs(settings))
    finished = client.get(study_path, headers=headers).json()
    assert finished["held_out_comparison"]["candidate"]["status"] == "completed"

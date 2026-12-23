import asyncio
import json
from collections.abc import Iterator
from time import perf_counter
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.app.accounting.ledger import unmetered_calls_for_tests
from backend.app.core.config import MAX_GENERATION_TIMEOUT_SECONDS, ModelPricing, Settings
from backend.app.core.errors import ApiError
from backend.app.evaluations import authoring
from backend.app.evaluations.schemas import TargetSnapshot
from backend.app.gateway.base import GatewayError, Message, ModelRequest, ModelResponse
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.refinement import generation
from backend.app.refinement.schemas import PriceLimit, RoundManifest
from backend.app.refinement.worker import LEASE

ORG = uuid4()
MODEL = "openai/generation-fixture"


@pytest.fixture(autouse=True)
def unmetered() -> Iterator[None]:
    # These tests check how requests are built and timed against fake providers, with no
    # ledger. Production calls without a meter are refused.
    with unmetered_calls_for_tests():
        yield


CASE = {
    "id": "arithmetic",
    "title": "Arithmetic",
    "input": {"messages": [{"role": "user", "content": "What is 2 + 2?"}]},
    "expected": {"reference_answer": "4"},
}
CANDIDATES = {
    "candidates": [
        {
            "prompt": "Answer with the reference value only.",
            "rationale": "The development case expects a bare answer.",
            "source_case_ids": ["arithmetic"],
        }
    ]
}


def settings(**overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        database_url="postgresql+asyncpg://fixture@127.0.0.1:1/fixture",
        redis_url="redis://127.0.0.1:1/0",
        live_model_keys={ORG: {MODEL: "synthetic-provider-key"}},
        **overrides,
    )


class RecordingGateway:
    def __init__(self, text: str | None = None, error: GatewayError | None = None) -> None:
        self.text = text
        self.error = error
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return ModelResponse(
            model_id=request.model_id, text=self.text, input_tokens=10, output_tokens=5
        )


def plan() -> authoring.EvaluationPlanDraft:
    request = authoring.PlanRequest(
        model_id=MOCK_MODEL, target_revision_id=uuid4(), objective="Check arithmetic."
    )
    return asyncio.run(authoring.plan_draft(settings(), ORG, request, "model"))


def draft_calls() -> dict[str, tuple[str, Any]]:
    fixture_plan = plan()
    generated = {"cases": [CASE], "review_notes": []}
    review = {"cases": [{"case_id": "arithmetic", "recommendation": "accepted", "issues": []}]}
    return {
        "plan": (
            fixture_plan.model_dump_json(),
            lambda config: authoring.plan_draft(
                config,
                ORG,
                authoring.PlanRequest(
                    model_id=MODEL, target_revision_id=uuid4(), objective="Check arithmetic."
                ),
                "model",
            ),
        ),
        "cases": (
            json.dumps(generated),
            lambda config: authoring.generate_cases(
                config,
                ORG,
                authoring.DatasetDraftRequest(model_id=MODEL, plan=fixture_plan, count=1),
            ),
        ),
        "review": (
            json.dumps(review),
            lambda config: authoring.validate_cases(
                config, ORG, authoring.ValidationRequest(model_id=MODEL, jsonl=json.dumps(CASE))
            ),
        ),
    }


def round_call(config: Settings) -> Any:
    return generation.generate_prompts(
        config,
        ORG,
        RoundManifest(
            count=1,
            optimizer_model_id=MODEL,
            prices={
                MODEL: PriceLimit(
                    pricing=ModelPricing(
                        effective_at="2026-01-01T00:00:00Z",
                        input_usd_per_million=1,
                        output_usd_per_million=1,
                    ),
                    max_context_tokens=1000,
                )
            },
        ),
        TargetSnapshot(
            target_id=uuid4(),
            revision_id=uuid4(),
            name="Target",
            version=1,
            model_id=MODEL,
            system_prompt="Answer the question.",
        ),
        [{"case_id": "arithmetic"}],
        [],
        1,
    )


def test_generation_timeout_defaults_to_120_seconds_and_fits_the_worker_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GENERATION_TIMEOUT_SECONDS", raising=False)
    assert settings().generation_timeout_seconds == 120
    monkeypatch.setenv("GENERATION_TIMEOUT_SECONDS", "90")
    assert settings().generation_timeout_seconds == 90
    for invalid in (0, MAX_GENERATION_TIMEOUT_SECONDS + 1):
        with pytest.raises(ValidationError):
            settings(generation_timeout_seconds=invalid)
    # Leave time for the job's database work before and after the optimizer call.
    assert LEASE.total_seconds() - MAX_GENERATION_TIMEOUT_SECONDS >= 30
    # Evaluation, judge, and calibration requests keep the gateway default.
    request = ModelRequest(model_id=MODEL, messages=[Message(role="user", content="Hi")])
    assert request.timeout_seconds == 30


@pytest.mark.parametrize("kind", ["plan", "cases", "review"])
def test_drafts_send_the_configured_timeout(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    text, call = draft_calls()[kind]
    gateway = RecordingGateway(text)
    monkeypatch.setattr(authoring, "model_gateway", lambda *_, **__: gateway)
    asyncio.run(call(settings(generation_timeout_seconds=95)))
    (request,) = gateway.requests
    assert request.timeout_seconds == 95
    assert request.max_output_tokens == 4096


@pytest.mark.parametrize("kind", ["plan", "cases", "review"])
def test_draft_timeouts_return_a_gateway_error(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    _, call = draft_calls()[kind]
    gateway = RecordingGateway(error=GatewayError("model_timeout", "The request timed out."))
    monkeypatch.setattr(authoring, "model_gateway", lambda *_, **__: gateway)
    with pytest.raises(ApiError) as exc:
        asyncio.run(call(settings()))
    assert (exc.value.status_code, exc.value.code) == (502, "model_timeout")


def test_prompt_generation_sends_the_configured_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = RecordingGateway(json.dumps(CANDIDATES))
    monkeypatch.setattr(generation, "model_gateway", lambda *_, **__: gateway)
    candidates, metrics, error = asyncio.run(round_call(settings(generation_timeout_seconds=95)))
    (request,) = gateway.requests
    assert request.timeout_seconds == 95
    assert error is None
    assert [item.prompt for item in candidates] == [CANDIDATES["candidates"][0]["prompt"]]
    assert metrics.estimated_cost_usd is not None


def test_prompt_generation_timeout_keeps_its_cost_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = RecordingGateway(error=GatewayError("model_timeout", "The request timed out."))
    monkeypatch.setattr(generation, "model_gateway", lambda *_, **__: gateway)
    candidates, metrics, error = asyncio.run(round_call(settings()))
    assert candidates == []
    assert error is not None and error.code == "model_timeout"
    # A timed-out provider call may still be billed, so its cost stays unknown.
    assert metrics.estimated_cost_usd is None
    assert metrics.latency_ms is not None


def slow_provider(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    observed: dict[str, Any] = {"cancelled": False}

    async def completion(**kwargs: Any) -> None:
        observed["timeout"] = kwargs["timeout"]
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            observed["cancelled"] = True
            raise

    monkeypatch.setattr(
        "backend.app.gateway.litellm.import_module",
        lambda _: SimpleNamespace(acompletion=completion, Timeout=TimeoutError),
    )
    return observed


def test_stalled_provider_is_cancelled_at_the_configured_draft_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed = slow_provider(monkeypatch)
    _, call = draft_calls()["review"]
    started = perf_counter()
    with pytest.raises(ApiError) as exc:
        asyncio.run(call(settings(generation_timeout_seconds=1)))
    assert perf_counter() - started < 5
    assert (exc.value.status_code, exc.value.code) == (502, "model_timeout")
    assert observed == {"timeout": 1, "cancelled": True}


def test_stalled_provider_is_cancelled_at_the_configured_generation_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed = slow_provider(monkeypatch)
    started = perf_counter()
    candidates, metrics, error = asyncio.run(round_call(settings(generation_timeout_seconds=1)))
    assert perf_counter() - started < 5
    assert candidates == [] and error is not None and error.code == "model_timeout"
    assert metrics.estimated_cost_usd is None
    assert observed == {"timeout": 1, "cancelled": True}

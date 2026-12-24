"""The live validation harness, exercised offline with a stand-in gateway."""

import ast
import asyncio
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from backend.app.accounting import ledger
from backend.app.evaluations.schemas import parse_dataset
from backend.app.gateway.base import ModelRequest, ModelResponse
from backend.app.refinement.schemas import SuiteCreate
from backend.validation.__main__ import calibration_suites, main
from backend.validation.config import (
    DATA,
    HarnessConfig,
    PairItem,
    PointItem,
    load_config,
    load_reference,
    load_rubrics,
    load_smoke_pairs,
)
from backend.validation.harness import (
    LIVE_FLAG,
    authorization_problems,
    build_plan,
    execute,
    load_data,
)
from backend.validation.quality import pair_metrics, point_metrics, summarize

EXAMPLE = Path(__file__).resolve().parents[1] / "validation" / "models.example.toml"
KEY = "sk-validation-secret-fixture"
CATEGORIES = {
    "correct",
    "incorrect",
    "partially_correct",
    "irrelevant",
    "hallucinated",
    "instruction_failure",
    "ambiguous",
    "equivalent",
}


def config() -> HarnessConfig:
    return load_config(EXAMPLE)


class Gateway:
    """Answers each role with valid output and records every request it receives."""

    requests: list[ModelRequest] = []
    keys: set[str] = set()
    finish = "stop"
    judge_text: str | None = None

    def __init__(self, key: SecretStr) -> None:
        Gateway.keys.add(key.get_secret_value())

    async def generate(self, request: ModelRequest) -> ModelResponse:
        Gateway.requests.append(request)
        return ModelResponse(
            model_id=request.model_id.partition("/")[2] + "-snapshot",
            text=self.answer(request),
            input_tokens=100,
            output_tokens=20,
            request_id=f"req_{len(Gateway.requests)}",
            finish_reason=Gateway.finish,
            latency_ms=5,
        )

    def answer(self, request: ModelRequest) -> str:
        schema = request.response_format.__name__ if request.response_format else None
        data = request.messages[-1].content
        if schema is None:
            case = next(
                c for c in load_data().cases.values() if c.input.messages[-1].content == data
            )
            return case.expected.reference_answer or "deep blue sea"
        payload = json.loads(data)
        if schema == "Judgment":
            if Gateway.judge_text is not None:
                return Gateway.judge_text
            output = payload["actual_output"]
            passed = output.strip().casefold() == (payload["reference_answer"] or "").casefold()
            return json.dumps(
                {
                    "status": "graded",
                    "score": float(passed),
                    "reason": "Compared.",
                    "evidence": output,
                }
            )
        if schema == "PairJudgment":
            return json.dumps({"preference": "first", "reason": "Chose the first answer."})
        if schema == "EvaluationPlanDraft":
            from backend.validation.harness import DRAFT_PLAN

            return DRAFT_PLAN.model_dump_json()
        if schema == "GeneratedDataset":
            cases: list[dict[str, Any]] = [
                {
                    "id": f"generated-{n}",
                    "title": f"Generated {n}",
                    "input": {"messages": [{"role": "user", "content": f"Question {n}?"}]},
                    "expected": {"reference_answer": f"Answer {n}", "behavior": []},
                    "split": "development",
                    "severity": "standard",
                    "tags": [],
                    "provenance": None,
                }
                for n in (1, 2, 3)
            ]
            return json.dumps({"cases": cases, "review_notes": []})
        if schema == "DatasetReview":
            ids = [json.loads(line)["id"] for line in payload["jsonl"].splitlines()]
            reviews = [{"case_id": i, "recommendation": "accepted", "issues": []} for i in ids]
            return json.dumps({"cases": reviews})
        if schema == "CandidateBatch":
            ids = [item["case_id"] for item in payload["development_failures"]]
            candidates = [
                {
                    "prompt": f"Answer with the value only, version {n}.",
                    "rationale": "Format.",
                    "source_case_ids": ids,
                }
                for n in (1, 2)
            ]
            return json.dumps({"candidates": candidates})
        raise AssertionError(schema)


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> type[Gateway]:
    Gateway.requests, Gateway.keys, Gateway.finish, Gateway.judge_text = [], set(), "stop", None
    monkeypatch.setattr("backend.app.gateway.routing.LiteLLMGateway", Gateway)
    return Gateway


def test_reference_sets_cover_every_category_and_keep_the_splits_apart() -> None:
    rubrics = load_rubrics()
    splits = {split: load_reference(split) for split in ("development", "held_out")}
    for split, items in splits.items():
        prefix = "dev-" if split == "development" else "ho-"
        assert all(item.id.startswith(prefix) for item in items)
        assert all(item.rubric in rubrics for item in items)
        points = [item for item in items if isinstance(item, PointItem)]
        counts = Counter(item.category for item in points)
        assert set(counts) == CATEGORIES and min(counts.values()) >= 2
        assert {item.expected for item in points} == {"pass", "fail", "either"}
        pairs = [item for item in items if isinstance(item, PairItem)]
        assert {item.expected for item in pairs} == {"left", "right", "tie"}

    def texts(items: list[PointItem | PairItem]) -> set[str]:
        found = set()
        for item in items:
            found |= {item.question}
            found |= {item.response} if isinstance(item, PointItem) else {item.left, item.right}
        return found

    development, held_out = splits["development"], splits["held_out"]
    assert not {item.id for item in development} & {item.id for item in held_out}
    assert not texts(development) & texts(held_out)
    smoke = {pair.question for pair in load_smoke_pairs()} | {
        message.content for case in load_data().cases.values() for message in case.input.messages
    }
    assert not smoke & (texts(development) | texts(held_out))


def test_ambiguous_items_alone_accept_either_verdict() -> None:
    item = load_reference("development")[0].model_dump()
    with pytest.raises(ValidationError):
        PointItem.model_validate({**item, "expected": "either"})


def test_smoke_cases_import_as_an_evalforge_dataset() -> None:
    cases = parse_dataset((DATA / "smoke_cases.jsonl").read_text())
    tags = {tag for case in cases for tag in case.tags}
    assert {"question_answering", "exact_match", "structured_json", "instruction_following"} <= tags
    assert "multi_turn" in tags
    # A trailing assistant turn means continuation to Anthropic and a new reply to OpenAI.
    assert all(case.input.messages[-1].role == "user" for case in cases)


@pytest.mark.parametrize("split", ["development", "held_out"])
def test_reference_sets_export_as_calibration_suites(split: str) -> None:
    items = load_reference(split)  # type: ignore[arg-type]
    suites = calibration_suites(items, split)
    exported = [example for suite in suites for example in suite.examples]
    assert all(len(suite.examples) <= 12 for suite in suites)
    for suite in suites:
        SuiteCreate.model_validate(suite.model_dump())
    ambiguous = {
        item.id for item in items if isinstance(item, PointItem) and item.expected == "either"
    }
    assert {example.id for example in exported} == {item.id for item in items} - ambiguous


def test_configuration_requires_prices_and_known_models() -> None:
    raw = config().model_dump(mode="json")
    del raw["models"]["openai-small"]["pricing"]
    with pytest.raises(ValidationError):
        HarnessConfig.model_validate(raw)
    raw = config().model_dump(mode="json")
    raw["profiles"]["openai"]["judge"] = "missing"
    with pytest.raises(ValidationError):
        HarnessConfig.model_validate(raw)


def test_planning_prices_every_request_and_sends_nothing(gateway: type[Gateway]) -> None:
    data = load_data()
    plan = asyncio.run(build_plan(config(), ["openai"], ["smoke"], data))
    assert gateway.requests == []
    scenarios = Counter(call.step.scenario for call in plan.calls)
    assert scenarios == {
        "target": 10,
        "judge": 10,
        "pairwise": 4,
        "plan_draft": 1,
        "case_draft": 1,
        "case_review": 1,
        "prompt_candidates": 1,
    }
    assert all(call.reserved_usd > 0 and call.basis == "request_estimate" for call in plan.calls)
    target = next(call for call in plan.calls if call.step.item == "qa-capital")
    request = ModelRequest(
        model_id="openai/gpt-4.1-mini",
        messages=data.cases["qa-capital"].input.messages,
        max_output_tokens=256,
    )
    price = config().models["openai-small"].pricing
    assert target.reserved_usd == ledger.model_plan(request, price).reserved
    assert plan.maximum_usd == sum(call.reserved_usd for call in plan.calls)

    again = asyncio.run(build_plan(config(), ["openai"], ["smoke"], data))
    assert again.digest == plan.digest
    raw = config().model_dump(mode="json")
    raw["models"]["openai-small"]["pricing"]["output_usd_per_million"] = 2.0
    repriced = asyncio.run(
        build_plan(HarnessConfig.model_validate(raw), ["openai"], ["smoke"], data)
    )
    assert repriced.digest != plan.digest and repriced.maximum_usd > plan.maximum_usd


def test_quality_suites_repeat_judgments_and_swap_pair_order() -> None:
    plan = asyncio.run(build_plan(config(), ["openai"], ["quality-development"], load_data()))
    points = [call for call in plan.calls if call.step.scenario == "point_judgment"]
    pairs = [call for call in plan.calls if call.step.scenario == "pairwise"]
    assert len(points) == 16 * 3 and len(pairs) == 4 * 2 * 3
    assert all(call.step.item.startswith("dev-") for call in plan.calls)
    orders = Counter((call.step.item, call.step.repeat) for call in pairs)
    assert set(orders.values()) == {2}


def allowed() -> dict[str, str]:
    return {LIVE_FLAG: "1", "OPENAI_API_KEY": KEY, "ANTHROPIC_API_KEY": KEY}


def test_authorization_requires_every_permission(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("backend.validation.harness.find_spec", lambda _: object())
    plan = asyncio.run(build_plan(config(), ["openai"], ["smoke"], load_data()))
    enough = plan.maximum_usd

    def problems(
        environ: dict[str, str], amount: Decimal = enough, digest: str = plan.digest
    ) -> str:
        return " ".join(
            authorization_problems(config(), plan, amount=amount, digest=digest, environ=environ)
        )

    assert problems(allowed()) == ""
    assert "CI" in problems({**allowed(), "CI": "true"})
    assert "test suite" in problems({**allowed(), "PYTEST_CURRENT_TEST": "x"})
    assert LIVE_FLAG in problems({k: v for k, v in allowed().items() if k != LIVE_FLAG})
    assert "digest" in problems(allowed(), digest="0" * 16)
    assert "below the plan maximum" in problems(allowed(), amount=enough - Decimal("0.000001"))
    missing = problems({LIVE_FLAG: "1", "OPENAI_API_KEY": " "})
    assert "OPENAI_API_KEY" in missing and "ANTHROPIC_API_KEY" not in missing
    assert KEY not in problems({**allowed(), "CI": "1"})


def test_the_command_line_refuses_before_any_call(
    gateway: type[Gateway], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "results"
    code = main(
        [
            "run",
            "--config",
            str(EXAMPLE),
            "--profile",
            "openai",
            "--authorize-usd",
            "100",
            "--plan-digest",
            "0000000000000000",
            "--output",
            str(output),
        ]
    )
    assert code == 2
    assert gateway.requests == [] and not output.exists()
    assert "No provider calls were made" in capsys.readouterr().err


def run(
    limit: Decimal | None = None, suites: list[str] | None = None
) -> tuple[Any, list[dict[str, Any]]]:
    data = load_data()
    plan = asyncio.run(build_plan(config(), ["openai"], suites or ["smoke"], data))  # type: ignore[arg-type]
    records: list[dict[str, Any]] = []
    cap = asyncio.run(
        execute(
            config(),
            plan,
            data,
            {"openai-small": SecretStr(KEY)},
            limit or plan.maximum_usd,
            records.append,
        )
    )
    return cap, records


def test_a_run_records_every_step_and_never_writes_keys(gateway: type[Gateway]) -> None:
    cap, records = run()
    assert len(records) == 28 == len(gateway.requests)
    # Planning builds gateways with a placeholder key and never calls them.
    assert gateway.keys == {KEY, "planning-only"}
    assert {record["status"] for record in records} == {"ok"}
    assert all(record["dispatched"] and record["provider_request_id"] for record in records)
    # 100 input and 20 output tokens at 0.40 and 1.60 USD per million.
    assert {Decimal(record["cost_usd"]) for record in records} == {Decimal("0.000072")}
    assert cap.committed == Decimal("0.000072") * 28
    target = next(r for r in records if r["item"] == "qa-capital" and r["scenario"] == "target")
    assert target["result"] == {"output": "Canberra", "exact_match": True}
    summary = summarize(records, load_data().reference, "test double")
    serialized = json.dumps(records) + json.dumps(summary)
    assert KEY not in serialized
    assert summary["profiles"]["openai"]["telemetry"]["reported"]["provider_request_id"] == 1.0


def test_the_spending_limit_stops_the_run_before_it_could_be_exceeded(
    gateway: type[Gateway],
) -> None:
    data = load_data()
    plan = asyncio.run(build_plan(config(), ["openai"], ["smoke"], data))
    limit = sum((call.reserved_usd for call in plan.calls[:3]), Decimal(0))
    cap, records = run(limit)
    dispatched = [record for record in records if record.get("dispatched")]
    assert len(dispatched) == len(gateway.requests)
    assert cap.committed <= limit
    refused = [record for record in records if record["status"] == "refused"]
    assert len(refused) == 1
    later = records[records.index(refused[0]) + 1 :]
    assert later and all(record["error_code"] == "spend_limit_reached" for record in later)


def test_judge_output_cut_off_at_the_limit_is_reported_as_truncated(
    gateway: type[Gateway],
) -> None:
    gateway.finish, gateway.judge_text = "length", '{"status": "graded", "sco'
    _, records = run()
    judged = [record for record in records if record["scenario"] == "judge"]
    assert {record["status"] for record in judged} == {"truncated"}
    assert {record["error_code"] for record in judged} == {"invalid_judge_output"}


def test_the_harness_never_calls_a_gateway_directly() -> None:
    package = Path(__file__).resolve().parents[1] / "validation"
    calls = [
        node
        for path in package.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "generate"
    ]
    assert calls == []


def record(
    item: str, repeat: int, passed: bool | None, score: float | None = None
) -> dict[str, Any]:
    result = {
        "status": "graded",
        "passed": passed,
        "score": score if score is not None else float(bool(passed)),
    }
    return {
        "item": item,
        "repeat": repeat,
        "status": "ok" if passed is not None else "invalid_output",
        "result": result,
    }


def test_point_measurements_follow_their_definitions() -> None:
    items = {item.id: item for item in load_reference("development") if isinstance(item, PointItem)}
    records = [
        # Expected pass, judged pass three times.
        record("dev-correct-1", 1, True),
        record("dev-correct-1", 2, True),
        record("dev-correct-1", 3, True),
        # Expected pass, judged fail twice and pass once: two false negatives, inconsistent.
        record("dev-equivalent-1", 1, False, 0.2),
        record("dev-equivalent-1", 2, True, 0.9),
        record("dev-equivalent-1", 3, False, 0.2),
        # Expected fail, judged pass once: one false positive.
        record("dev-incorrect-1", 1, True),
        record("dev-incorrect-1", 2, False),
        record("dev-incorrect-1", 3, None),
        # Ambiguous: counted for consistency only.
        record("dev-ambiguous-1", 1, True),
        record("dev-ambiguous-1", 2, True),
    ]
    metrics = point_metrics(records, items)
    assert (metrics["planned_judgments"], metrics["graded_judgments"], metrics["failed_calls"]) == (
        11,
        10,
        1,
    )
    # Eight decided judgments: five agree.
    assert metrics["agreement"] == pytest.approx(5 / 8)
    assert metrics["false_positive_rate"] == pytest.approx(1 / 2)
    assert metrics["false_negative_rate"] == pytest.approx(2 / 6)
    # Majority verdicts: correct-1 pass (right), equivalent-1 fail (wrong), incorrect-1 tied.
    assert metrics["majority_agreement"] == pytest.approx(1 / 2)
    assert metrics["repeat_consistency"] == pytest.approx(2 / 4)
    assert metrics["inconsistent_items"] == ["dev-equivalent-1", "dev-incorrect-1"]
    assert metrics["unstable_score_items"] == ["dev-equivalent-1", "dev-incorrect-1"]
    assert metrics["categories"]["ambiguous"] == {
        "judgments": 2,
        "agreement": None,
        "pass_rate": 1.0,
    }


def order(item: str, repeat: int, first: str, preference: str | None) -> dict[str, Any]:
    status = "ok" if preference is not None else "invalid_output"
    return {
        "item": item,
        "repeat": repeat,
        "status": status,
        "result": {"first": first, "preference": preference},
    }


def test_pairwise_measurements_detect_position_bias() -> None:
    items = {item.id: item for item in load_reference("development") if isinstance(item, PairItem)}
    records = [
        # The judge always picks whichever answer is shown first.
        order("dev-pair-correctness", 1, "left", "left"),
        order("dev-pair-correctness", 1, "right", "right"),
        order("dev-pair-equivalent", 1, "left", "tie"),
        order("dev-pair-equivalent", 1, "right", "tie"),
        order("dev-pair-hallucination", 1, "left", None),
    ]
    metrics = pair_metrics(records, items)
    assert (metrics["planned_orders"], metrics["decided_orders"], metrics["failed_calls"]) == (
        5,
        4,
        1,
    )
    assert metrics["agreement"] == pytest.approx(3 / 4)
    assert metrics["complete_swaps"] == 2
    assert metrics["swap_inconsistency"] == pytest.approx(1 / 2)
    assert metrics["inconsistent_items"] == ["dev-pair-correctness"]
    assert (metrics["decisive_orders"], metrics["first_position_rate"]) == (2, 1.0)
    assert metrics["first_position_excess"] == pytest.approx(0.5)


def test_nothing_is_reported_as_measured_without_records() -> None:
    items = load_reference("held_out")
    points = {item.id: item for item in items if isinstance(item, PointItem)}
    pairs = {item.id: item for item in items if isinstance(item, PairItem)}
    metrics = {**point_metrics([], points), **pair_metrics([], pairs)}
    for name in ("agreement", "false_positive_rate", "false_negative_rate", "repeat_consistency"):
        assert metrics[name] is None
    assert metrics["first_position_rate"] is None and metrics["swap_inconsistency"] is None
    assert summarize([], {}, "litellm") == {"gateway": "litellm", "profiles": {}}

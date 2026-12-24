"""Opt-in smoke tests and judge validation against live model providers.

Steps call the same functions the API and workers use: the rubric judge, the pairwise
calibration judge, the drafting roles, the prompt optimizer, and the gateway. Planning runs each
step until its request reaches the meter, prices the exact request with the provider-call
ledger's estimator, and stops before anything is sent. Execution reserves each call against the
authorized amount the same way and refuses any call that could exceed it.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
from importlib.util import find_spec
from typing import Any, Literal, override
from uuid import UUID, uuid4

from pydantic import SecretStr
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource

from backend.app.accounting import ledger
from backend.app.accounting.ledger import CallRefused, Meter, metering, send
from backend.app.core.config import ModelPricing, RegisteredModel, SecretReference, Settings
from backend.app.core.errors import ApiError
from backend.app.evaluations.authoring import (
    DatasetDraftRequest,
    EvaluationPlanDraft,
    PlanRequest,
    TestCategory,
    ValidationRequest,
    generate_cases,
    plan_draft,
    validate_cases,
)
from backend.app.evaluations.grading import exact_match, grade_with_judge
from backend.app.evaluations.schemas import (
    DatasetCase,
    ExecutionPolicy,
    Grade,
    JudgeConfig,
    ReleasePolicy,
    RunBudget,
    TargetSnapshot,
    parse_dataset,
)
from backend.app.gateway.base import (
    GatewayError,
    ModelGateway,
    ModelRequest,
    ModelResponse,
)
from backend.app.gateway.routing import model_gateway
from backend.app.refinement.calibration import paired_order
from backend.app.refinement.generation import generate_prompts
from backend.app.refinement.schemas import CalibrationManifest, PairLabel, PriceLimit, RoundManifest
from backend.validation.config import (
    DATA,
    HarnessConfig,
    ModelEntry,
    PairItem,
    PointItem,
    Role,
    load_reference,
    load_rubrics,
    load_smoke_pairs,
)

HARNESS_VERSION = 1
LIVE_FLAG = "EVALFORGE_LIVE_VALIDATION"
# A synthetic organization. The harness never reads or writes the EvalForge database.
ORGANIZATION = UUID("00000000-0000-4000-8000-00000000e7a1")
SYNTHETIC_ID = UUID("00000000-0000-4000-8000-00000000e7a2")
Suite = Literal["smoke", "quality-development", "quality-held-out"]
SUITES: tuple[Suite, ...] = ("smoke", "quality-development", "quality-held-out")
Status = Literal[
    "ok", "invalid_output", "truncated", "timeout", "provider_error", "refused", "skipped"
]
# Each output token of a target becomes judge input. Planning assumes at most four bytes per
# token. The ledger's estimator then counts each byte as a token, a fourfold margin.
PLACEHOLDER_BYTES_PER_TOKEN = 4

LIBRARY_FACTS = (
    "Synthetic library facts: The Central branch opens 09:00 to 18:00 Monday to Friday and "
    "10:00 to 14:00 on Saturday. It is closed on Sunday. Books can be borrowed for 21 days. "
    "There are no late fees."
)
DRAFT_PLAN = EvaluationPlanDraft(
    target_type="model",
    categories=[
        TestCategory(name="opening_hours", goal="Check answers about branch hours.", case_count=2),
        TestCategory(
            name="clarification",
            goal="Check that the assistant asks which branch when none is named.",
            case_count=1,
        ),
    ],
    metrics=["planned case pass rate"],
    evidence_requirements=["Reference answer from the library facts"],
    rubric="Pass when the answer matches the library facts and invents no fees.",
    execution=ExecutionPolicy(),
    budget=RunBudget(max_duration_seconds=300),
    release=ReleasePolicy(),
    open_questions=[],
)
OPTIMIZER_TARGET = TargetSnapshot(
    target_id=SYNTHETIC_ID,
    revision_id=SYNTHETIC_ID,
    name="Validation target",
    version=1,
    model_id="openai/placeholder",
    system_prompt="You are a helpful assistant.",
    constraints=["Answer in English."],
)
REVIEW_CASES = ("qa-capital", "qa-symbol", "exact-sum")
REVIEW_FACTS = "Canberra is the capital of Australia. The symbol for gold is Au. 17 + 25 = 42."


class SpendRefused(CallRefused):
    """The call could exceed the authorized amount, so it was not sent."""


class PlanOnly(CallRefused):
    """Planning stops every step here, before its request reaches a gateway."""


class HarnessSettings(Settings):
    """Settings built only from the harness configuration, never from .env or the environment."""

    @classmethod
    @override
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


def harness_settings(config: HarnessConfig, keys: Mapping[str, SecretStr]) -> Settings:
    registry = {
        entry.model_id: RegisteredModel(
            pricing=entry.pricing, secret_ref=SecretReference(name=name)
        )
        for name, entry in config.models.items()
    }
    return HarnessSettings(
        app_env="test",
        database_url=SecretStr("postgresql+asyncpg://validation@127.0.0.1/validation"),
        redis_url=SecretStr("redis://127.0.0.1:6379/0"),
        model_registry={ORGANIZATION: registry},
        model_secrets={ORGANIZATION: dict(keys)},
    )


@dataclass(frozen=True)
class Step:
    suite: Suite
    scenario: str
    item: str
    role: Role
    repeat: int = 1
    order: Literal["left", "right"] | None = None


@dataclass
class Data:
    cases: dict[str, DatasetCase]
    smoke_pairs: dict[str, PairItem]
    reference: dict[str, PointItem | PairItem]
    rubrics: dict[str, str]


def load_data() -> Data:
    cases = parse_dataset((DATA / "smoke_cases.jsonl").read_text(encoding="utf-8"))
    reference = [*load_reference("development"), *load_reference("held_out")]
    return Data(
        cases={case.id: case for case in cases},
        smoke_pairs={item.id: item for item in load_smoke_pairs()},
        reference={item.id: item for item in reference},
        rubrics=load_rubrics(),
    )


def suite_steps(suite: Suite, data: Data, repeats: int) -> list[Step]:
    if suite == "smoke":
        steps: list[Step] = []
        for case_id in data.cases:
            steps.append(Step(suite, "target", case_id, "target"))
            steps.append(Step(suite, "judge", case_id, "judge"))
        for pair_id in data.smoke_pairs:
            steps.append(Step(suite, "pairwise", pair_id, "judge", order="left"))
            steps.append(Step(suite, "pairwise", pair_id, "judge", order="right"))
        steps.append(Step(suite, "plan_draft", "library-plan", "author"))
        steps.append(Step(suite, "case_draft", "library-cases", "author"))
        steps.append(Step(suite, "case_review", "smoke-review", "author"))
        steps.append(Step(suite, "prompt_candidates", "smoke-failures", "optimizer"))
        return steps
    prefix = "dev-" if suite == "quality-development" else "ho-"
    items = [item for item in data.reference.values() if item.id.startswith(prefix)]
    steps = []
    # Repeats run as whole passes, so each item's repeats are spread across the run.
    for repeat in range(1, repeats + 1):
        for item in items:
            if isinstance(item, PointItem):
                steps.append(Step(suite, "point_judgment", item.id, "judge", repeat))
                continue
            # Alternate which order goes first so neither order always runs first.
            orders: tuple[Literal["left", "right"], ...] = (
                ("left", "right") if repeat % 2 else ("right", "left")
            )
            for order in orders:
                steps.append(Step(suite, "pairwise", item.id, "judge", repeat, order))
    return steps


@dataclass
class Dispatch:
    request: ModelRequest
    plan: ledger.Plan
    response: ModelResponse | None = None
    error: GatewayError | None = None
    interrupted: bool = False


class Recorder(Meter):
    """Prices each request before dispatch and keeps what happened to it."""

    def __init__(self, prices: Mapping[str, ModelPricing]) -> None:
        super().__init__()
        self.prices = prices
        self.dispatches: list[Dispatch] = []

    def price(self, request: ModelRequest) -> ledger.Plan:
        # The ledger's estimator without a context window: a registered window would reserve
        # the whole window for every call.
        return ledger.model_plan(request, self.prices.get(request.model_id))

    @override
    async def call(self, gateway: ModelGateway, request: ModelRequest) -> ModelResponse:
        opened = len(self.dispatches)
        try:
            response = await super().call(gateway, request)
        except GatewayError as exc:
            if len(self.dispatches) > opened:
                self.dispatches[-1].error = exc
            raise
        except CallRefused:
            raise
        except BaseException:
            if len(self.dispatches) > opened:
                self.dispatches[-1].interrupted = True
            raise
        self.dispatches[-1].response = response
        return response


class Planner(Recorder):
    @override
    async def open(self, request: ModelRequest) -> UUID:
        self.dispatches.append(Dispatch(request, self.price(request)))
        raise PlanOnly


class SpendCap(Recorder):
    def __init__(self, prices: Mapping[str, ModelPricing], limit: Decimal) -> None:
        super().__init__(prices)
        self.limit = limit

    def charge(self, dispatch: Dispatch) -> Decimal:
        """A known charge when usage was reported, otherwise the reservation."""
        cost = actual_cost(dispatch)
        if cost is not None:
            return cost
        if dispatch.error is not None and not dispatch.error.sent:
            return Decimal(0)
        assert dispatch.plan.reserved is not None
        return dispatch.plan.reserved

    @property
    def committed(self) -> Decimal:
        return sum((self.charge(item) for item in self.dispatches), Decimal(0))

    @override
    async def open(self, request: ModelRequest) -> UUID:
        plan = self.price(request)
        if plan.reserved is None or self.committed + plan.reserved > self.limit:
            raise SpendRefused
        self.dispatches.append(Dispatch(request, plan))
        return uuid4()


def actual_cost(dispatch: Dispatch) -> Decimal | None:
    """The charge the provider-call ledger would settle for this call."""
    if dispatch.response is None:
        return None
    response = dispatch.response
    return ledger.charge(dispatch.plan.pricing, response.input_tokens, response.output_tokens)


@dataclass
class Context:
    config: HarnessConfig
    profile: str
    settings: Settings
    data: Data
    outputs: dict[str, str | None] = field(default_factory=dict)

    def model(self, role: Role) -> ModelEntry:
        return self.config.models[getattr(self.config.profiles[self.profile], role)]

    @property
    def prices(self) -> dict[str, ModelPricing]:
        return {entry.model_id: entry.pricing for entry in self.config.models.values()}

    def judge(self, rubric: str) -> JudgeConfig:
        return JudgeConfig(
            model_id=self.model("judge").model_id,
            rubric=self.data.rubrics[rubric],
            pass_threshold=self.config.limits.pass_threshold,
        )

    @property
    def judge_policy(self) -> ExecutionPolicy:
        limits = self.config.limits
        return ExecutionPolicy(
            timeout_seconds=limits.timeout_seconds, max_output_tokens=limits.judge_output_tokens
        )


Outcome = tuple[Status, str | None, dict[str, Any]]


def failure(code: str) -> Status:
    if code == "model_timeout":
        return "timeout"
    if code.startswith("invalid_"):
        return "invalid_output"
    return "provider_error"


def grade_outcome(grade: Grade) -> Outcome:
    result = grade.model_dump(mode="json", exclude={"metrics", "requested_model_id"})
    if grade.status == "grader_error":
        assert grade.error is not None
        code = grade.error.code
        if code == "invalid_judge_output" and "evidence" in grade.reason:
            code = "judge_evidence_not_in_output"
        return failure(grade.error.code), code, result
    return "ok", None, result


def pair_label(item: PairItem) -> PairLabel:
    return PairLabel(
        id=item.id,
        kind="pair",
        question=item.question,
        reference=item.reference,
        left_answer=item.left,
        right_answer=item.right,
        human_preference=item.expected,
    )


async def perform(step: Step, ctx: Context) -> Outcome:
    settings, data, limits = ctx.settings, ctx.data, ctx.config.limits
    if step.scenario == "target":
        case = data.cases[step.item]
        request = ModelRequest(
            model_id=ctx.model("target").model_id,
            messages=case.input.messages,
            timeout_seconds=limits.timeout_seconds,
            max_output_tokens=limits.target_output_tokens,
        )
        try:
            response = await send(model_gateway(settings, ORGANIZATION, request.model_id), request)
        except GatewayError as exc:
            ctx.outputs[case.id] = None
            return failure(exc.code), exc.code, {}
        ctx.outputs[case.id] = response.text
        grade = exact_match(response.text, case.expected.reference_answer)
        return "ok", None, {"output": response.text, "exact_match": grade.passed}

    if step.scenario == "judge":
        case = data.cases[step.item]
        output = ctx.outputs.get(case.id)
        if output is None or not output.strip():
            return "skipped", "no_target_output", {}
        grade = await grade_with_judge(
            settings, ORGANIZATION, ctx.judge("smoke"), ctx.judge_policy, case, output, ctx.prices
        )
        return grade_outcome(grade)

    if step.scenario == "point_judgment":
        item = data.reference[step.item]
        assert isinstance(item, PointItem)
        case = DatasetCase.model_validate(
            {
                "id": item.id,
                "title": "Reference judgment",
                "input": {"messages": [{"role": "user", "content": item.question}]},
                "expected": {"reference_answer": item.reference},
            }
        )
        grade = await grade_with_judge(
            settings,
            ORGANIZATION,
            ctx.judge(item.rubric),
            ctx.judge_policy,
            case,
            item.response,
            ctx.prices,
        )
        return grade_outcome(grade)

    if step.scenario == "pairwise":
        pair = data.smoke_pairs.get(step.item) or data.reference[step.item]
        assert isinstance(pair, PairItem) and step.order is not None
        judge = ctx.model("judge")
        manifest = CalibrationManifest(
            judge=ctx.judge(pair.rubric),
            prices={judge.model_id: PriceLimit(pricing=judge.pricing)},
        )
        order = await paired_order(settings, ORGANIZATION, manifest, pair_label(pair), step.order)
        result: dict[str, Any] = {
            "first": order.first,
            "preference": order.preference,
            "reason": order.reason,
        }
        if order.error is not None:
            return failure(order.error.code), order.error.code, result
        return "ok", None, result

    if step.scenario == "prompt_candidates":
        optimizer = ctx.model("optimizer")
        source = [
            {
                "case_id": case_id,
                "status": "fail",
                "messages": data.cases[case_id].input.model_dump(mode="json")["messages"],
                "expected": {
                    "reference_answer": data.cases[case_id].expected.reference_answer,
                    "behavior": [],
                },
                "observed_output": observed,
            }
            for case_id, observed in (
                ("qa-capital", "The capital city of Australia is Canberra."),
                ("exact-sum", "17 + 25 = 42"),
            )
        ]
        candidates, _, error = await generate_prompts(
            settings,
            ORGANIZATION,
            RoundManifest(
                count=2,
                optimizer_model_id=optimizer.model_id,
                prices={optimizer.model_id: PriceLimit(pricing=optimizer.pricing)},
            ),
            OPTIMIZER_TARGET.model_copy(update={"model_id": ctx.model("target").model_id}),
            source,
            [],
            1,
        )
        result = {"candidates": [item.model_dump(mode="json") for item in candidates]}
        if error is not None:
            return failure(error.code), error.code, result
        return "ok", None, result

    author = ctx.model("author").model_id
    try:
        if step.scenario == "plan_draft":
            plan = await plan_draft(
                settings,
                ORGANIZATION,
                PlanRequest(
                    model_id=author,
                    target_revision_id=SYNTHETIC_ID,
                    objective="Evaluate an assistant that answers questions about a synthetic "
                    "library's opening hours and loan rules.",
                    requirements="Answers must match the published hours. The assistant must "
                    "ask which branch is meant when none is named. It must not invent fees.",
                ),
                "model",
            )
            return "ok", None, plan.model_dump(mode="json")
        if step.scenario == "case_draft":
            draft = await generate_cases(
                settings,
                ORGANIZATION,
                DatasetDraftRequest(
                    model_id=author, plan=DRAFT_PLAN, source_material=LIBRARY_FACTS, count=3
                ),
            )
            return "ok", None, draft.model_dump(mode="json")
        if step.scenario == "case_review":
            jsonl = "\n".join(data.cases[case_id].model_dump_json() for case_id in REVIEW_CASES)
            review = await validate_cases(
                settings,
                ORGANIZATION,
                ValidationRequest(
                    model_id=author,
                    jsonl=jsonl,
                    source_material=REVIEW_FACTS,
                    rubric=data.rubrics["smoke"],
                ),
            )
            return "ok", None, review.model_dump(mode="json")
    except ApiError as exc:
        return failure(exc.code), exc.code, {}
    raise ValueError(f"Unknown scenario {step.scenario}")


@dataclass(frozen=True)
class PlannedCall:
    profile: str
    step: Step
    model_id: str
    basis: str
    max_input_tokens: int | None
    max_output_tokens: int | None
    reserved_usd: Decimal


@dataclass(frozen=True)
class Plan:
    profiles: tuple[str, ...]
    suites: tuple[Suite, ...]
    calls: tuple[PlannedCall, ...]
    digest: str

    @property
    def maximum_usd(self) -> Decimal:
        return sum((call.reserved_usd for call in self.calls), Decimal(0))

    def totals(self) -> dict[tuple[str, str, str], tuple[int, Decimal]]:
        totals: dict[tuple[str, str, str], tuple[int, Decimal]] = {}
        for call in self.calls:
            key = (call.profile, call.step.suite, call.model_id)
            count, amount = totals.get(key, (0, Decimal(0)))
            totals[key] = (count + 1, amount + call.reserved_usd)
        return totals


def plan_keys(config: HarnessConfig) -> dict[str, SecretStr]:
    # Planning constructs gateways but never calls them, so no real key is needed.
    return {name: SecretStr("planning-only") for name in config.models}


async def build_plan(
    config: HarnessConfig, profiles: list[str], suites: list[Suite], data: Data
) -> Plan:
    settings = harness_settings(config, plan_keys(config))
    calls: list[PlannedCall] = []
    for profile in profiles:
        ctx = Context(config, profile, settings, data)
        placeholder = "x" * (PLACEHOLDER_BYTES_PER_TOKEN * config.limits.target_output_tokens)
        ctx.outputs = dict.fromkeys(data.cases, placeholder)
        planner = Planner(ctx.prices)
        for suite in suites:
            for step in suite_steps(suite, data, config.limits.repeats):
                opened = len(planner.dispatches)
                with metering(planner):
                    try:
                        await perform(step, ctx)
                    except PlanOnly:
                        pass
                    else:
                        raise RuntimeError(f"Step {step} finished without a model call")
                if step.scenario == "target":
                    ctx.outputs[step.item] = placeholder
                [dispatch] = planner.dispatches[opened:]
                plan = dispatch.plan
                if plan.reserved is None:
                    raise ValueError(f"{plan.model_id} has no price, so it cannot be authorized")
                calls.append(
                    PlannedCall(
                        profile,
                        step,
                        dispatch.request.model_id,
                        plan.basis,
                        plan.max_input_tokens,
                        plan.max_output_tokens,
                        plan.reserved,
                    )
                )
    material = {
        "harness_version": HARNESS_VERSION,
        "limits": config.limits.model_dump(mode="json"),
        "models": {
            name: entry.model_dump(mode="json", exclude={"api_key_env"})
            for name, entry in sorted(config.models.items())
        },
        "profiles": {name: config.profiles[name].model_dump() for name in profiles},
        "calls": [
            [
                call.profile,
                call.step.suite,
                call.step.scenario,
                call.step.item,
                call.step.role,
                call.step.repeat,
                call.step.order,
                call.model_id,
                call.max_input_tokens,
                call.max_output_tokens,
                str(call.reserved_usd),
            ]
            for call in calls
        ],
    }
    digest = sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()[:16]
    return Plan(tuple(profiles), tuple(suites), tuple(calls), digest)


def authorization_problems(
    config: HarnessConfig,
    plan: Plan,
    *,
    amount: Decimal,
    digest: str,
    environ: Mapping[str, str],
) -> list[str]:
    """Every reason the run may not dispatch. An empty list authorizes it."""
    problems = []
    if environ.get("CI", "").strip().lower() not in {"", "0", "false"}:
        problems.append("Live validation never runs in CI.")
    if "PYTEST_CURRENT_TEST" in environ:
        problems.append("Live validation never runs inside the test suite.")
    if environ.get(LIVE_FLAG) != "1":
        problems.append(f"Set {LIVE_FLAG}=1 to allow live provider calls.")
    if digest != plan.digest:
        problems.append(
            f"The authorized digest does not match the current plan ({plan.digest}). "
            "Review the plan again and authorize its digest."
        )
    if amount < plan.maximum_usd:
        problems.append(
            f"The authorized amount of {amount} USD is below the plan maximum of "
            f"{plan.maximum_usd} USD."
        )
    names = {getattr(config.profiles[p], role) for p in plan.profiles for role in ROLES}
    missing = sorted(
        {
            config.models[name].api_key_env
            for name in names
            if not environ.get(config.models[name].api_key_env, "").strip()
        }
    )
    if missing:
        problems.append("Set the provider key environment variables: " + ", ".join(missing))
    if find_spec("litellm") is None:
        problems.append("Install the live extra with uv sync --locked --extra live.")
    return problems


ROLES: tuple[Role, ...] = ("target", "judge", "author", "optimizer")


def dispatch_fields(dispatch: Dispatch | None) -> dict[str, Any]:
    if dispatch is None:
        return {"dispatched": False}
    response, error = dispatch.response, dispatch.error
    cost = actual_cost(dispatch)
    return {
        "dispatched": not (error is not None and not error.sent),
        "reported_model_id": response.model_id if response else None,
        "provider_request_id": response.request_id if response else None,
        "finish_reason": response.finish_reason if response else None,
        "input_tokens": response.input_tokens if response else None,
        "output_tokens": response.output_tokens if response else None,
        "latency_ms": response.latency_ms if response else None,
        "status_code": error.status_code if error else None,
        "error_type": error.error_type
        if error
        else ("Interrupted" if dispatch.interrupted else None),
        "reserved_usd": str(dispatch.plan.reserved),
        "cost_usd": None if cost is None else str(cost),
    }


async def execute(
    config: HarnessConfig,
    plan: Plan,
    data: Data,
    keys: Mapping[str, SecretStr],
    limit: Decimal,
    write: Any,
) -> SpendCap:
    """Run the authorized plan and pass one record per step to write."""
    settings = harness_settings(config, keys)
    cap = SpendCap({entry.model_id: entry.pricing for entry in config.models.values()}, limit)
    stopped = False
    for profile in plan.profiles:
        ctx = Context(config, profile, settings, data)
        for planned in [call for call in plan.calls if call.profile == profile]:
            step = planned.step
            record: dict[str, Any] = {
                "profile": profile,
                "suite": step.suite,
                "scenario": step.scenario,
                "item": step.item,
                "role": step.role,
                "repeat": step.repeat,
                "order": step.order,
                "model_id": planned.model_id,
            }
            if stopped:
                write({**record, "status": "skipped", "error_code": "spend_limit_reached"})
                continue
            opened = len(cap.dispatches)
            with metering(cap):
                try:
                    status, code, result = await perform(step, ctx)
                except SpendRefused:
                    status, code, result = "refused", "spend_limit_reached", {}
                    stopped = True
            dispatches = cap.dispatches[opened:]
            if len(dispatches) > 1:
                raise RuntimeError(f"Step {step} made more than one model call")
            dispatch = dispatches[0] if dispatches else None
            fields = dispatch_fields(dispatch)
            if status == "invalid_output" and fields.get("finish_reason") == "length":
                status = "truncated"
            write({**record, **fields, "status": status, "error_code": code, "result": result})
    return cap

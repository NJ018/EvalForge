"""Plan, authorize, and run live provider validation.

python -m backend.validation plan --config FILE [--profile NAME] [--suite NAME]
python -m backend.validation run --config FILE --profile NAME --suite NAME \
    --authorize-usd AMOUNT --plan-digest DIGEST [--output DIR]
python -m backend.validation summarize DIR
python -m backend.validation export-calibration --split development --output DIR
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast

from pydantic import SecretStr

from backend.app.refinement.schemas import PairLabel, PointLabel, SuiteCreate
from backend.validation.config import PairItem, PointItem, load_config, load_reference
from backend.validation.harness import (
    LIVE_FLAG,
    ROLES,
    SUITES,
    Plan,
    Suite,
    authorization_problems,
    build_plan,
    execute,
    load_data,
)
from backend.validation.quality import markdown, summarize

SUITE_SIZE = 12


def amount(raw: str) -> Decimal:
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("Enter an amount in USD, such as 1.50.") from None
    if not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError("Enter a positive amount in USD.")
    return value


def describe(plan: Plan) -> str:
    lines = ["Profile  Suite                Model                                  Calls  Max USD"]
    for (profile, suite, model), (count, total) in sorted(plan.totals().items()):
        lines.append(f"{profile:<8} {suite:<20} {model:<38} {count:>5}  {total:.6f}")
    lines += [
        f"Maximum for this plan: {plan.maximum_usd:.6f} USD over {len(plan.calls)} calls.",
        f"Plan digest: {plan.digest}",
        "",
        "The maximum prices each request with the provider-call ledger's estimator: one token "
        "per byte of input plus fixed overheads, and the full output limit. Judge inputs assume "
        "target outputs of four bytes per token. Provider billing can differ, and free tiers "
        "are not assumed.",
    ]
    return "\n".join(lines)


def plan_from(args: argparse.Namespace) -> tuple[Any, Plan, Any]:
    config = load_config(args.config)
    profiles = args.profile or sorted(config.profiles)
    unknown = sorted(set(profiles) - set(config.profiles))
    if unknown:
        raise SystemExit(f"Unknown profiles: {', '.join(unknown)}")
    suites = cast(list[Suite], args.suite or ["smoke"])
    data = load_data()
    return config, asyncio.run(build_plan(config, profiles, suites, data)), data


def command_plan(args: argparse.Namespace) -> int:
    _, plan, _ = plan_from(args)
    print(describe(plan))
    profiles = " ".join(f"--profile {name}" for name in plan.profiles)
    suites = " ".join(f"--suite {name}" for name in plan.suites)
    print(
        f"\nTo authorize exactly this plan, run with {LIVE_FLAG}=1 and:\n"
        f"python -m backend.validation run --config {args.config} {profiles} {suites} "
        f"--authorize-usd {plan.maximum_usd.quantize(Decimal('0.01'), rounding='ROUND_CEILING')} "
        f"--plan-digest {plan.digest}"
    )
    return 0


def command_run(args: argparse.Namespace) -> int:
    config, plan, data = plan_from(args)
    problems = authorization_problems(
        config, plan, amount=args.authorize_usd, digest=args.plan_digest, environ=os.environ
    )
    if problems:
        print("No provider calls were made:", file=sys.stderr)
        for problem in problems:
            print(f"- {problem}", file=sys.stderr)
        return 2
    output: Path = args.output or Path("validation-results") / datetime.now(UTC).strftime(
        "%Y%m%dT%H%M%SZ"
    )
    if output.exists() and any(output.iterdir()):
        print(f"{output} already holds results. Choose a new directory.", file=sys.stderr)
        return 2
    output.mkdir(parents=True, exist_ok=True)
    names = {getattr(config.profiles[p], role) for p in plan.profiles for role in ROLES}
    keys = {name: SecretStr(os.environ[config.models[name].api_key_env]) for name in names}
    (output / "plan.json").write_text(
        json.dumps(
            {
                "digest": plan.digest,
                "authorized_usd": str(args.authorize_usd),
                "maximum_usd": str(plan.maximum_usd),
                "profiles": list(plan.profiles),
                "suites": list(plan.suites),
                "limits": config.limits.model_dump(mode="json"),
                "models": {
                    name: config.models[name].model_dump(mode="json") for name in sorted(names)
                },
            },
            indent=2,
        )
        + "\n"
    )
    print(describe(plan))
    print(f"\nRunning. Records are written to {output / 'calls.jsonl'} as each call finishes.")
    records: list[dict[str, Any]] = []
    with (output / "calls.jsonl").open("w", encoding="utf-8") as calls:

        def write(record: dict[str, Any]) -> None:
            records.append(record)
            calls.write(json.dumps(record, ensure_ascii=False) + "\n")
            calls.flush()

        cap = asyncio.run(execute(config, plan, data, keys, args.authorize_usd, write))
    write_summary(output, records, data.reference)
    print(f"\nCommitted spend, counting unknown charges at their reservation: {cap.committed} USD.")
    print(f"Summary: {output / 'summary.md'}")
    return 0


def write_summary(output: Path, records: list[dict[str, Any]], reference: Any) -> None:
    summary = summarize(records, reference, "litellm")
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (output / "summary.md").write_text(markdown(summary))
    print(markdown(summary))


def command_summarize(args: argparse.Namespace) -> int:
    lines = (args.results / "calls.jsonl").read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines if line.strip()]
    write_summary(args.results, records, load_data().reference)
    return 0


def calibration_suites(items: list[PointItem | PairItem], split: str) -> list[SuiteCreate]:
    """Reference items as calibration suites, one rubric per suite. Ambiguous items have no
    reference verdict and are left out."""
    by_rubric: dict[str, list[PointLabel | PairLabel]] = {}
    for item in items:
        if isinstance(item, PointItem):
            if item.expected == "either":
                continue
            score = (
                1.0
                if item.expected == "pass"
                else 0.5
                if item.category == "partially_correct"
                else 0.0
            )
            label: PointLabel | PairLabel = PointLabel(
                id=item.id,
                kind="point",
                question=item.question,
                reference=item.reference,
                answer=item.response,
                human_pass=item.expected == "pass",
                human_score=score,
            )
        else:
            label = PairLabel(
                id=item.id,
                kind="pair",
                question=item.question,
                reference=item.reference,
                left_answer=item.left,
                right_answer=item.right,
                human_preference=item.expected,
            )
        by_rubric.setdefault(item.rubric, []).append(label)
    suites = []
    for rubric, labels in sorted(by_rubric.items()):
        for start in range(0, len(labels), SUITE_SIZE):
            part = start // SUITE_SIZE + 1
            suites.append(
                SuiteCreate(
                    name=f"Validation {split} {rubric} {part}",
                    examples=labels[start : start + SUITE_SIZE],
                )
            )
    return suites


def command_export(args: argparse.Namespace) -> int:
    args.output.mkdir(parents=True, exist_ok=True)
    for suite in calibration_suites(load_reference(args.split), args.split):
        path = args.output / (suite.name.lower().replace(" ", "-") + ".json")
        path.write_text(suite.model_dump_json(indent=2, exclude_none=True) + "\n")
        print(path)
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="python -m backend.validation", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    for name in ("plan", "run"):
        command = commands.add_parser(name)
        command.add_argument("--config", type=Path, required=True)
        command.add_argument("--profile", action="append")
        command.add_argument("--suite", action="append", choices=SUITES)
    run = commands.choices["run"]
    run.add_argument("--authorize-usd", type=amount, required=True)
    run.add_argument("--plan-digest", required=True)
    run.add_argument("--output", type=Path)
    summary = commands.add_parser("summarize")
    summary.add_argument("results", type=Path)
    export = commands.add_parser("export-calibration")
    export.add_argument("--split", choices=("development", "held_out"), required=True)
    export.add_argument("--output", type=Path, required=True)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    handlers = {
        "plan": command_plan,
        "run": command_run,
        "summarize": command_summarize,
        "export-calibration": command_export,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())

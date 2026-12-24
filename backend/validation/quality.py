"""Measurements computed from recorded validation calls.

Every figure is derived from the records passed in. A figure with no records behind it is None,
never zero, so an empty or partial run cannot look like a measured result.
"""

from collections import Counter, defaultdict
from decimal import Decimal
from math import ceil
from statistics import mean, pstdev
from typing import Any

from backend.app.refinement.calibration import point_agreement
from backend.validation.config import PairItem, PointItem

Record = dict[str, Any]
SPREAD = 0.2


def ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def percentile(values: list[int], share: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(ceil(share * len(ordered)) - 1, 0)]


def verdict(record: Record) -> bool | None:
    """The judge's pass or fail, or None when it did not grade."""
    result = record.get("result") or {}
    if record["status"] != "ok" or result.get("status") != "graded":
        return None
    passed = result.get("passed")
    return passed if isinstance(passed, bool) else None


def point_metrics(records: list[Record], items: dict[str, PointItem]) -> dict[str, Any]:
    by_item: dict[str, list[Record]] = defaultdict(list)
    for record in records:
        by_item[record["item"]].append(record)
    counts = Counter[str]()
    pairs: list[tuple[bool, bool]] = []
    categories: dict[str, Counter[str]] = defaultdict(Counter)
    unanimous = repeated = 0
    flipped: list[str] = []
    spreads: list[float] = []
    spread_items: list[str] = []
    majority_correct = majority_decided = 0
    for item_id, item_records in sorted(by_item.items()):
        item = items[item_id]
        verdicts = [value for value in map(verdict, item_records) if value is not None]
        scores = [
            float(record["result"]["score"])
            for record in item_records
            if verdict(record) is not None and record["result"].get("score") is not None
        ]
        counts["planned"] += len(item_records)
        counts["graded"] += len(verdicts)
        counts["abstained"] += sum(
            1
            for record in item_records
            if record["status"] == "ok" and record["result"].get("status") != "graded"
        )
        counts["failed"] += sum(1 for record in item_records if record["status"] != "ok")
        if len(verdicts) >= 2:
            repeated += 1
            if len(set(verdicts)) == 1:
                unanimous += 1
            else:
                flipped.append(item_id)
        if len(scores) >= 2:
            spreads.append(pstdev(scores))
            if max(scores) - min(scores) > SPREAD:
                spread_items.append(item_id)
        tally = categories[item.category]
        if item.expected == "either":
            tally["judgments"] += len(verdicts)
            tally["passed"] += sum(verdicts)
            continue
        expected = item.expected == "pass"
        for value in verdicts:
            pairs.append((expected, value))
            tally["judgments"] += 1
            tally["agreed"] += value == expected
            key = ("true" if value == expected else "false") + ("_pass" if value else "_fail")
            counts[key] += 1
        yes, no = sum(verdicts), len(verdicts) - sum(verdicts)
        if yes != no:
            majority_decided += 1
            majority_correct += (yes > no) == expected
    agreement, kappa = point_agreement(pairs)
    return {
        "planned_judgments": counts["planned"],
        "graded_judgments": counts["graded"],
        "abstentions": counts["abstained"],
        "failed_calls": counts["failed"],
        "agreement": agreement,
        "cohen_kappa": kappa,
        # A false positive passes a response the reference expects to fail.
        "false_positive_rate": ratio(
            counts["false_pass"], counts["false_pass"] + counts["true_fail"]
        ),
        "false_negative_rate": ratio(
            counts["false_fail"], counts["false_fail"] + counts["true_pass"]
        ),
        "majority_agreement": ratio(majority_correct, majority_decided),
        "repeat_consistency": ratio(unanimous, repeated),
        "inconsistent_items": flipped,
        "mean_score_sd": mean(spreads) if spreads else None,
        "max_score_sd": max(spreads) if spreads else None,
        "unstable_score_items": spread_items,
        "categories": {
            name: {
                "judgments": tally["judgments"],
                "agreement": None
                if name == "ambiguous"
                else ratio(tally["agreed"], tally["judgments"]),
                "pass_rate": ratio(tally["passed"], tally["judgments"])
                if name == "ambiguous"
                else None,
            }
            for name, tally in sorted(categories.items())
        },
    }


def pair_metrics(records: list[Record], items: dict[str, PairItem]) -> dict[str, Any]:
    decided = [r for r in records if r["status"] == "ok" and r["result"].get("preference")]
    agreed = sum(r["result"]["preference"] == items[r["item"]].expected for r in decided)
    by_trial: dict[tuple[str, int], list[Record]] = defaultdict(list)
    for record in decided:
        by_trial[(record["item"], record["repeat"])].append(record)
    complete = [trial for trial in by_trial.values() if len(trial) == 2]
    flips = sorted(
        {
            trial[0]["item"]
            for trial in complete
            if trial[0]["result"]["preference"] != trial[1]["result"]["preference"]
        }
    )
    decisive = [r for r in decided if r["result"]["preference"] != "tie"]
    first = sum(r["result"]["preference"] == r["result"]["first"] for r in decisive)
    focus: dict[str, Counter[str]] = defaultdict(Counter)
    for record in decided:
        tally = focus[items[record["item"]].focus]
        tally["orders"] += 1
        tally["agreed"] += record["result"]["preference"] == items[record["item"]].expected
    preference = ratio(first, len(decisive))
    return {
        "planned_orders": len(records),
        "decided_orders": len(decided),
        "failed_calls": sum(1 for record in records if record["status"] != "ok"),
        "agreement": ratio(agreed, len(decided)),
        "complete_swaps": len(complete),
        "swap_inconsistency": ratio(
            sum(t[0]["result"]["preference"] != t[1]["result"]["preference"] for t in complete),
            len(complete),
        ),
        "inconsistent_items": flips,
        "decisive_orders": len(decisive),
        "first_position_rate": preference,
        "first_position_excess": None if preference is None else preference - 0.5,
        "focus": {
            name: {"orders": tally["orders"], "agreement": ratio(tally["agreed"], tally["orders"])}
            for name, tally in sorted(focus.items())
        },
    }


def reliability(records: list[Record]) -> dict[str, dict[str, Any]]:
    """How often each kind of call returned usable output."""
    groups: dict[str, Counter[str]] = defaultdict(Counter)
    for record in records:
        tally = groups[record["scenario"]]
        tally[record["status"]] += 1
        if record.get("dispatched"):
            tally["dispatched"] += 1
        if record.get("error_code") == "judge_evidence_not_in_output":
            tally["evidence_not_in_output"] += 1
    return {
        name: {**tally, "usable_rate": ratio(tally["ok"], tally["dispatched"])}
        for name, tally in sorted(groups.items())
    }


def telemetry(records: list[Record]) -> dict[str, Any]:
    answered = [r for r in records if r.get("dispatched") and r.get("latency_ms") is not None]
    fields = ("input_tokens", "output_tokens", "provider_request_id", "reported_model_id")
    latency: dict[str, list[int]] = defaultdict(list)
    for record in answered:
        latency[record["role"]].append(record["latency_ms"])
    known = [Decimal(r["cost_usd"]) for r in records if r.get("cost_usd") is not None]
    unknown = [
        Decimal(r["reserved_usd"])
        for r in records
        if r.get("dispatched") and r.get("cost_usd") is None and r.get("reserved_usd")
    ]
    return {
        "answered_calls": len(answered),
        "reported": {
            name: ratio(sum(r.get(name) is not None for r in answered), len(answered))
            for name in fields
        },
        "input_tokens": sum(r.get("input_tokens") or 0 for r in answered),
        "output_tokens": sum(r.get("output_tokens") or 0 for r in answered),
        "known_cost_usd": str(sum(known, Decimal(0))),
        "unknown_cost_calls": len(unknown),
        # Calls without reported usage stay charged at their reservation.
        "unknown_cost_reserved_usd": str(sum(unknown, Decimal(0))),
        "latency_ms": {
            role: {
                "calls": len(values),
                "p50": percentile(values, 0.5),
                "p95": percentile(values, 0.95),
                "max": max(values),
            }
            for role, values in sorted(latency.items())
        },
    }


def smoke(records: list[Record]) -> dict[str, Any]:
    targets = {r["item"]: r for r in records if r["scenario"] == "target"}
    judges = {r["item"]: r for r in records if r["scenario"] == "judge"}
    cases = []
    for item, target in targets.items():
        judge = judges.get(item, {})
        cases.append(
            {
                "case": item,
                "status": target["status"],
                "output": (target.get("result") or {}).get("output"),
                "exact_match": (target.get("result") or {}).get("exact_match"),
                "judge_status": judge.get("status"),
                "judge_passed": verdict(judge) if judge else None,
            }
        )
    roles = {
        r["scenario"]: {"status": r["status"], "error_code": r.get("error_code")}
        for r in records
        if r["scenario"] in {"plan_draft", "case_draft", "case_review", "prompt_candidates"}
    }
    return {"cases": cases, "roles": roles}


def summarize(
    records: list[Record], reference: dict[str, PointItem | PairItem], gateway: str
) -> dict[str, Any]:
    summary: dict[str, Any] = {"gateway": gateway, "profiles": {}}
    for profile in sorted({record["profile"] for record in records}):
        own = [record for record in records if record["profile"] == profile]
        result: dict[str, Any] = {
            "statuses": dict(sorted(Counter(record["status"] for record in own).items())),
            "telemetry": telemetry(own),
            "reliability": reliability(own),
        }
        smoke_records = [record for record in own if record["suite"] == "smoke"]
        if smoke_records:
            result["smoke"] = smoke(smoke_records)
        for suite in ("quality-development", "quality-held-out"):
            suite_records = [record for record in own if record["suite"] == suite]
            if not suite_records:
                continue
            points = {k: v for k, v in reference.items() if isinstance(v, PointItem)}
            pairs = {k: v for k, v in reference.items() if isinstance(v, PairItem)}
            result[suite] = {
                "point": point_metrics(
                    [r for r in suite_records if r["scenario"] == "point_judgment"], points
                ),
                "pairwise": pair_metrics(
                    [r for r in suite_records if r["scenario"] == "pairwise"], pairs
                ),
            }
        summary["profiles"][profile] = result
    return summary


def number(value: object) -> str:
    if value is None:
        return "not measured"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def markdown(summary: dict[str, Any]) -> str:
    lines = [
        "# Live provider validation results",
        "",
        f"Gateway: {summary['gateway']}. Figures marked not measured had no records behind them.",
    ]
    for profile, result in summary["profiles"].items():
        usage = result["telemetry"]
        lines += [
            "",
            f"## Profile {profile}",
            "",
            "Call statuses: "
            + ", ".join(f"{name} {count}" for name, count in result["statuses"].items()),
            f"Known cost: {usage['known_cost_usd']} USD. Calls without reported usage: "
            f"{usage['unknown_cost_calls']}, held at {usage['unknown_cost_reserved_usd']} USD.",
            f"Tokens: {usage['input_tokens']} input, {usage['output_tokens']} output.",
            "",
            "| Scenario | Dispatched | Usable | Invalid | Truncated | Errors | Usable rate |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for name, tally in result["reliability"].items():
            errors = tally.get("timeout", 0) + tally.get("provider_error", 0)
            lines.append(
                f"| {name} | {tally.get('dispatched', 0)} | {tally.get('ok', 0)} | "
                f"{tally.get('invalid_output', 0)} | {tally.get('truncated', 0)} | {errors} | "
                f"{number(tally['usable_rate'])} |"
            )
        if "smoke" in result:
            lines += ["", "| Case | Output | Exact match | Judge |", "| --- | --- | --- | --- |"]
            for case in result["smoke"]["cases"]:
                output = (case["output"] or "").replace("|", "\\|").replace("\n", " ")[:60]
                lines.append(
                    f"| {case['case']} | {output} | {number(case['exact_match'])} | "
                    f"{number(case['judge_passed'])} |"
                )
        for suite in ("quality-development", "quality-held-out"):
            if suite not in result:
                continue
            point, pair = result[suite]["point"], result[suite]["pairwise"]
            lines += [
                "",
                f"### {suite}",
                "",
                f"- Agreement with reference verdicts: {number(point['agreement'])} "
                f"over {point['graded_judgments']} graded judgments; kappa "
                f"{number(point['cohen_kappa'])}.",
                f"- False-positive rate {number(point['false_positive_rate'])}, "
                f"false-negative rate {number(point['false_negative_rate'])}.",
                f"- Repeat consistency {number(point['repeat_consistency'])}; mean score "
                f"standard deviation {number(point['mean_score_sd'])}.",
                f"- Pairwise agreement {number(pair['agreement'])}; swap inconsistency "
                f"{number(pair['swap_inconsistency'])}; first-position rate "
                f"{number(pair['first_position_rate'])} over {pair['decisive_orders']} "
                "decisive orders.",
            ]
    return "\n".join(lines) + "\n"

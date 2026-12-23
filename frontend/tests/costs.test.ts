import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { amount, costRows, plainDecimal, spendSummary, usd } from "../app/costs.ts";
import type { RunCosts, Spend } from "../app/costs.ts";

describe("exact USD formatting", () => {
  test("keeps every digit that the API recorded", () => {
    assert.equal(usd("0.000123456789"), "$0.000123456789");
    assert.equal(usd("1234567.5"), "$1,234,567.5");
    assert.equal(usd("100.0"), "$100");
    assert.equal(usd("0"), "$0");
    assert.equal(usd("-0.25"), "-$0.25");
  });

  test("expands exponent notation from Python decimals", () => {
    assert.equal(plainDecimal("1E-12"), "0.000000000001");
    assert.equal(plainDecimal("1.5E-7"), "0.00000015");
    assert.equal(plainDecimal("0E-8"), "0");
    assert.equal(plainDecimal("-0E-8"), "0");
    assert.equal(plainDecimal("1.25E+3"), "1250");
    assert.equal(usd("7.5E-11"), "$0.000000000075");
  });

  test("formats a signed cost change without a currency symbol", () => {
    assert.equal(amount("-1.5E-7"), "-0.00000015");
    assert.equal(amount("12345.000000000001"), "12,345.000000000001");
    assert.equal(amount(null), null);
  });

  test("reports missing or malformed amounts as unavailable", () => {
    assert.equal(usd(null), "Unavailable");
    assert.equal(usd(undefined), "Unavailable");
    assert.equal(usd("NaN"), "Unavailable");
    assert.equal(usd("1e"), "Unavailable");
  });
});

const settled: RunCosts = {
  external_calls: 2,
  known_cost_usd: "0.5",
  known_cost_calls: 2,
  unknown_cost_calls: 0,
  reserved_cost_usd: "0",
  reserved_calls: 0,
  unsettled_cost_usd: "0",
  unsettled_cost_calls: 0,
  exceeded_reservation_calls: 0,
  exceeded_reservation_usd: "0",
  cost_limit_usd: null,
  available_budget_usd: null,
};

describe("run cost rows", () => {
  test("show only known costs when every call settled", () => {
    assert.deepEqual(costRows(settled), [["Known actual cost", "$0.5 from 2 of 2 calls"]]);
  });

  test("separate reservations, unsettled maximums, unknown calls, and the budget", () => {
    const rows = costRows({
      ...settled,
      external_calls: 5,
      known_cost_calls: 1,
      known_cost_usd: "1.5E-7",
      reserved_cost_usd: "0.25",
      reserved_calls: 1,
      unsettled_cost_usd: "3",
      unsettled_cost_calls: 2,
      unknown_cost_calls: 1,
      exceeded_reservation_calls: 1,
      exceeded_reservation_usd: "0.1",
      cost_limit_usd: "10",
      available_budget_usd: null,
    });
    assert.deepEqual(rows, [
      ["Known actual cost", "$0.00000015 from 1 of 5 calls"],
      ["Active reservations", "$0.25 for 1 call in flight"],
      ["Unsettled at reserved maximum", "$3 for 2 calls"],
      ["Calls with unknown cost", "1 of 5"],
      ["Charged above reservation", "1 call · $0.1 over the reserved amounts"],
      ["Cost limit", "$10 · Available unavailable while some call costs are unknown"],
    ]);
  });

  test("show the available budget when every charge is bounded", () => {
    const rows = costRows({ ...settled, cost_limit_usd: "1", available_budget_usd: "0.5" });
    assert.deepEqual(rows.at(-1), ["Cost limit", "$1 · Available $0.5"]);
  });

  test("count no calls as zero known cost", () => {
    const rows = costRows({ ...settled, external_calls: 0, known_cost_calls: 0, known_cost_usd: null });
    assert.deepEqual(rows, [["Known actual cost", "$0 from 0 of 0 calls"]]);
  });
});

describe("budget summaries", () => {
  const spend: Spend = {
    known_cost_usd: "0.00024",
    reserved_cost_usd: "0",
    unsettled_cost_usd: "0",
    unsettled_cost_calls: 0,
    unknown_cost_calls: 0,
    exceeded_reservation_calls: 0,
    cost_unavailable: false,
    remaining_usd: "0.00676",
    available_budget_usd: "0.00676",
  };

  test("show known cost and the remaining budget", () => {
    assert.equal(spendSummary(spend, "0.007"), "$0.00024 known cost of $0.007 · $0.00676 available");
  });

  test("never present unknown costs as available budget", () => {
    const summary = spendSummary({
      ...spend,
      reserved_cost_usd: "0.009192",
      unsettled_cost_usd: "0.003048",
      unsettled_cost_calls: 1,
      unknown_cost_calls: 2,
      exceeded_reservation_calls: 1,
      cost_unavailable: true,
      // The calculated remainder leaves the unknown calls out. It is never shown as available.
      remaining_usd: "0.987520",
      available_budget_usd: null,
    }, "1");
    assert.equal(summary, [
      "$0.00024 known cost of $1",
      "$0.009192 reserved for calls in flight",
      "$0.003048 unsettled at reserved maximum for 1 call",
      "1 call charged above reservation",
      "2 calls with unknown cost, so no budget is available",
    ].join(" · "));
  });
});

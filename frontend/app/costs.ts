// The API sends money as decimal strings, sometimes in exponent form such as "1.5E-7".
// These helpers format them digit by digit so no recorded charge is rounded away.

export type RunCosts = {
  external_calls: number;
  known_cost_usd: string | null;
  known_cost_calls: number;
  unknown_cost_calls: number;
  reserved_cost_usd: string;
  reserved_calls: number;
  unsettled_cost_usd: string;
  unsettled_cost_calls: number;
  exceeded_reservation_calls: number;
  exceeded_reservation_usd: string;
  cost_limit_usd: string | null;
  available_budget_usd: string | null;
};

export type Spend = {
  known_cost_usd: string;
  reserved_cost_usd: string;
  unsettled_cost_usd: string;
  unsettled_cost_calls: number;
  unknown_cost_calls: number;
  exceeded_reservation_calls: number;
  cost_unavailable: boolean;
  /** @deprecated A calculation that leaves out calls of unknown cost. Use available_budget_usd. */
  remaining_usd: string;
  /** What new work may reserve. Null while any charge is unknown. */
  available_budget_usd: string | null;
};

const DECIMAL = /^([+-]?)(\d+)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$/;

/** Rewrite a decimal string in plain notation, or return null when it is not a number. */
export function plainDecimal(value: string): string | null {
  const match = DECIMAL.exec(value.trim());
  if (!match) return null;
  const [, sign, whole, fraction = "", exponent = "0"] = match;
  let digits = whole + fraction;
  let point = whole.length + Number(exponent);
  if (point <= 0) {
    digits = "0".repeat(1 - point) + digits;
    point = 1;
  } else if (point > digits.length) {
    digits += "0".repeat(point - digits.length);
  }
  const integer = digits.slice(0, point).replace(/^0+(?=\d)/, "");
  const decimals = digits.slice(point).replace(/0+$/, "");
  const negative = sign === "-" && /[1-9]/.test(digits);
  return `${negative ? "-" : ""}${integer}${decimals ? `.${decimals}` : ""}`;
}

/** Group the digits of a decimal amount without rounding it, or return null. */
export function amount(value: string | null | undefined): string | null {
  const plain = value == null ? null : plainDecimal(value);
  if (plain == null) return null;
  const negative = plain.startsWith("-");
  const [integer, decimals] = (negative ? plain.slice(1) : plain).split(".");
  const grouped = integer.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${negative ? "-" : ""}${grouped}${decimals ? `.${decimals}` : ""}`;
}

/** Format a USD amount with every recorded digit. */
export function usd(value: string | null | undefined): string {
  const grouped = amount(value);
  if (grouped == null) return "Unavailable";
  return grouped.startsWith("-") ? `-$${grouped.slice(1)}` : `$${grouped}`;
}

function nonzero(value: string | null | undefined): boolean {
  return value != null && /[1-9]/.test(plainDecimal(value) ?? "");
}

function calls(count: number): string {
  return `${count} ${count === 1 ? "call" : "calls"}`;
}

/** Label and value rows for a run's cost states. Every call is counted in one state only. */
export function costRows(metrics: RunCosts): [string, string][] {
  const rows: [string, string][] = [
    ["Known actual cost", `${usd(metrics.known_cost_usd ?? "0")} from ${metrics.known_cost_calls} of ${calls(metrics.external_calls)}`],
  ];
  if (metrics.reserved_calls > 0) {
    rows.push(["Active reservations", `${usd(metrics.reserved_cost_usd)} for ${calls(metrics.reserved_calls)} in flight`]);
  }
  if (metrics.unsettled_cost_calls > 0) {
    rows.push(["Unsettled at reserved maximum", `${usd(metrics.unsettled_cost_usd)} for ${calls(metrics.unsettled_cost_calls)}`]);
  }
  if (metrics.unknown_cost_calls > 0) {
    rows.push(["Calls with unknown cost", `${metrics.unknown_cost_calls} of ${metrics.external_calls}`]);
  }
  if (metrics.exceeded_reservation_calls > 0) {
    rows.push(["Charged above reservation", `${calls(metrics.exceeded_reservation_calls)} · ${usd(metrics.exceeded_reservation_usd)} over the reserved amounts`]);
  }
  if (metrics.cost_limit_usd != null) {
    const available = metrics.available_budget_usd == null
      ? "unavailable while some call costs are unknown"
      : usd(metrics.available_budget_usd);
    rows.push(["Cost limit", `${usd(metrics.cost_limit_usd)} · Available ${available}`]);
  }
  return rows;
}

/** One line for a study or calibration budget. */
export function spendSummary(spend: Spend, limit: string): string {
  const parts = [`${usd(spend.known_cost_usd)} known cost of ${usd(limit)}`];
  if (nonzero(spend.reserved_cost_usd)) parts.push(`${usd(spend.reserved_cost_usd)} reserved for calls in flight`);
  if (spend.unsettled_cost_calls > 0) {
    parts.push(`${usd(spend.unsettled_cost_usd)} unsettled at reserved maximum for ${calls(spend.unsettled_cost_calls)}`);
  }
  if (spend.exceeded_reservation_calls > 0) {
    parts.push(`${calls(spend.exceeded_reservation_calls)} charged above reservation`);
  }
  parts.push(spend.available_budget_usd == null
    ? `${calls(spend.unknown_cost_calls)} with unknown cost, so no budget is available`
    : `${usd(spend.available_budget_usd)} available`);
  return parts.join(" · ");
}

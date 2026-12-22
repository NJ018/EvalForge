# Changelog

Notable changes to EvalForge. Dates use UTC.

## Unreleased

### Fixed

- Prompt optimization: a trial or held-out reservation above the 10,000 USD per-run budget limit now returns `422 refinement_budget_insufficient` instead of `500`. Reservations still round up to eight decimal places before the remaining budget is checked.
- Trace evidence: `repeat`, attempt `number`, and `revision` are validated against the execution policy and trace limits. Values outside 1–5, 1–3, and 1–101 return `422` instead of `404` or a `500` from an integer overflow.
- Markdown reports: large values no longer use scientific notation, durations keep up to three decimals, and estimated costs keep every recorded digit, so fractions of a cent stay visible.
- Failure analysis: a whitespace-only reference answer is reported only as `missing_reference`, matching exact-match grading, and no longer also as a grading failure.
- Drafting and optimizer calls use `GENERATION_TIMEOUT_SECONDS`, which defaults to 120 seconds and accepts 1–150. Other model calls keep their existing timeouts.
- Project page: a newly registered target or imported dataset is selected after saving, so the next save adds a revision or version instead of a duplicate. Repeated submissions are ignored while a request is pending.

### Added

- Frontend unit tests run with `npm --prefix frontend test` and in CI.

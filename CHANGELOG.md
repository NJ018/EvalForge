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
- LiteLLM no longer downloads its model catalog and Anthropic beta-header map from GitHub when it is imported. It uses the copies bundled with the locked release, so request formatting cannot change between two runs of the same release.
- `LITELLM_DROP_PARAMS` or `LITELLM_MODIFY_PARAMS` in the environment can no longer make LiteLLM drop or rewrite request parameters. A parameter a model rejects fails the call.
- Importing LiteLLM no longer copies variables from a `.env` file into the process environment. In its default mode LiteLLM loaded the first `.env` file above its install directory, which for a virtual environment inside the repository is the project's own file. Settings built afterwards, including ones that exclude `.env` on purpose, picked up its values.
- Anthropic calls record the provider's `request-id` header as `provider_request_id`. They previously recorded an ID that LiteLLM generated, which cannot be found in Anthropic's usage records.
- The LiteLLM import no longer blocks the worker's event loop, and latency is timed around the provider request only. A worker's first model call previously included about three seconds of import time.
- Failed provider calls keep the HTTP status and client exception type and are logged as `provider_call.failed`. The provider's message is still discarded. LiteLLM's feedback banner no longer interrupts JSON logs on standard output.

### Added

- Frontend unit tests run with `npm --prefix frontend test` and in CI.
- Provider-call ledger (migration `0009_provider_calls`). Every potentially billable target, judge, calibration, optimizer, and draft call is recorded and its maximum cost reserved before dispatch. The result and the actual charge commit together, settlement is idempotent, and charges above a reservation are kept in full.
- Lease tokens on refinement jobs, so a worker whose lease expired can no longer write results. It can still record the charge of a call it already sent.
- Administrator reconciliation of provider charges, including calls made before the ledger, with append-only records of previous values, evidence, credential ID, and request ID. A call's `revision` changes with every settlement, recovery, or reconciliation, so a reconciliation cannot overwrite a charge that settled after it was prepared, and a late response cannot overwrite a reconciliation. See `GET /api/v1/projects/{project_id}/provider-calls` and the [operations guide](OPERATIONS.md#provider-costs-and-reconciliation).
- Run metrics, Markdown reports, the study panel, and calibration results show known cost, active reservations, unsettled calls held at their reserved maximum, unknown costs, and the available budget separately. The frontend formats amounts from the API's decimal strings without rounding.
- [VALIDATION.md](VALIDATION.md) lists what EvalForge implements for real providers and how each part is verified. Wire tests run the locked LiteLLM release against canned OpenAI and Anthropic replies with sockets blocked, and check the exact request body, headers, structured-output format, truncation, and error mapping. They run when the `live` extra is installed.
- An opt-in live validation harness, `python -m backend.validation`, with smoke cases and reference judgment datasets split into development and held-out sets. It prices every call before asking for authorization and cannot send anything under CI or pytest, without `EVALFORGE_LIVE_VALIDATION=1`, or without a matching plan digest and spending limit.

### Changed

- A run with a cost limit reserves each call's estimated maximum before sending it. The limit must cover the first call's reservation, not only its expected charge. A limit that the previous rules accepted can now stop a run before its first call.
- Run metrics exclude calls released before dispatch from `external_calls`. `estimated_cost_usd` stays empty while any call is in flight, unsettled, or unknown.
- A calibration or optimizer call that reports no usage is held at its context-bound reservation and no longer ends calibration with `calibration_cost_unavailable` when the remaining budget still covers that maximum.
- The restore drill compares columns, constraints, and indexes as well as every row after a same-schema restore, ledger tables included. It skips the ledger tables and `refinement_jobs.lease_token` only when it compares data across the migration round trip, because the downgrade removes them, and it reports how many ledger records the backup held.
- JSON logs include the ledger fields `call_id`, `model_id`, `basis`, `count`, `observed_cost_usd`, `input_tokens`, `output_tokens`, and `error_code`.
- A model call without an active ledger meter is refused with `UnmeteredCall` before it is sent and logged as `provider_call.unmetered`. It was previously sent without a ledger row. No production path made such a call.
- A context-window reservation counts as a true maximum only when the request certainly fits the registered window. A larger request still reserves the window, but if it never settles its cost is unknown instead of held at the reservation.
- Study and calibration `spend` adds `available_budget_usd`, which is `null` while any charge is unknown, matching run metrics. `remaining_usd` is unchanged for existing clients and marked deprecated, because it leaves calls of unknown cost out. Study budget checks and the frontend use `available_budget_usd`.
- The restore drill compares definitions exactly except for the one varchar `IN` list form that PostgreSQL rewrites on restore. It previously ignored every cast and parenthesis, which could hide a change in operator precedence or a cast. Column types now include precision and length, and a failed comparison names the definitions that differ.

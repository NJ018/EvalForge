# Live provider validation

This guide records what EvalForge implements for real model providers, how each part has been verified, and how to run the opt-in live checks. It uses three verification levels throughout.

| Level | Meaning |
| --- | --- |
| Mock | Covered by tests that use the mock model `mock/fixture-v1` or a stand-in for the LiteLLM module. These tests show EvalForge's own logic. They say nothing about a provider. |
| Wire | Covered by [`test_litellm_wire.py`](backend/tests/test_litellm_wire.py), which runs the locked LiteLLM release with sockets blocked and canned provider replies. It shows the exact request EvalForge sends and how it reads a reply. It does not show that a provider accepts the request. |
| Live | Confirmed against a provider's API. **No feature has been verified live yet.** The harness below is how to do it. |

## Implementation inventory

Of the 11 roles in the README, seven make model calls. The other four are deterministic code with the same purpose.

| Role or capability | Implementation | Model call | Verified |
| --- | --- | --- | --- |
| Target execution | Direct-model targets send the case messages, with the target's system prompt and constraints prepended. HTTP targets call approved endpoints. | Yes, for direct-model targets | Mock, wire |
| LLM Judge | `rubric_judge.v1` returns one score from 0 to 1 against a pass threshold, a reason, and a verbatim excerpt of the output, or abstains. Criterion-level scores and an uncertainty field described in the README are not implemented. | Yes | Mock, wire |
| Pairwise judge | `pairwise_judge.v1` prefers the first answer, the second, a tie, or abstains. It is used only in calibration. Runs cannot compare two outputs. | Yes | Mock, wire |
| Evaluation Planner | Returns a reviewable `EvaluationPlanDraft`. | Yes | Wire. The mock path returns a fixed plan without a model call. |
| Dataset Generator | Returns up to 12 draft cases, revalidated as a dataset and marked synthetic. | Yes | Wire. The mock path returns fixtures without a model call. |
| Dataset Validator | Deterministic checks for duplicate and near-duplicate inputs, missing references, and credential-like text, then a model review. The stricter of the two recommendations wins. | Yes | Wire. The mock path is deterministic only. |
| Prompt Optimizer | Proposes up to 6 system prompts linked to selected development failures. Candidates run on development cases, one is frozen, and the held-out comparison needs human approval. | Yes | Mock, wire |
| Judge Calibration | Runs the rubric judge and the pairwise judge in both orders on up to 12 human labels per suite. Agreement, Cohen's kappa, mean absolute error, swap disagreement, and first-position preference are calculated deterministically. Judgments are not repeated. | Yes, through the two judges | Mock, wire |
| RAG Evaluator | Deterministic retrieval metrics and grounding checks against reviewed phrases and citations. | No | Mock |
| Trajectory Evaluator | Deterministic checks of tool sequences, confirmations, and verified state. | No | Mock |
| Safety and Red Team | Deterministic policy checks over traces for data scopes, confirmations, and refusals. It does not generate adversarial cases. | No | Mock |
| Failure Analysis | Deterministic grouping of recorded symptoms with labeled hypotheses. | No | Mock |
| Report Generator | Deterministic Markdown and JSON reports from stored results. | No | Mock |

| Area | State |
| --- | --- |
| Graders | `exact_match.v1` compares stripped text exactly, including case. It runs on every case unless an evidence policy turns it off, and every grade must pass. A case without a reference answer therefore ends in `error`, even when a judge passes it. Schema, rule, numeric, and artifact graders from the README are not implemented. |
| Structured output | The judges, drafting roles, and optimizer request a JSON schema from the provider and validate the reply locally with Pydantic. Targets never receive a response format, so their output is graded as returned. |
| Datasets | JSONL import of up to 100 cases and 256 KB, immutable versions, and development, calibration, and held-out splits. Drafts are never saved or run without an explicit import. |
| Providers | The LiteLLM SDK, an optional `live` extra pinned to `litellm-core==1.112.9`. Only `openai/` and `anthropic/` models are accepted. Google, Groq, and local endpoints shown in the README diagram are not supported. |

## Provider compatibility

| Requirement | State | Verified |
| --- | --- | --- |
| Provider model IDs | `openai/<model>` or `anthropic/<model>`. The prefix selects a fixed API base, and LiteLLM sends the bare model name. | Wire |
| Credentials from the environment | `LIVE_MODEL_KEYS`, or `MODEL_REGISTRY` with `MODEL_SECRETS`, per organization. Keys travel only in the `Authorization` or `x-api-key` header and never appear in errors or logs. | Mock, wire |
| Structured JSON | OpenAI receives a strict `json_schema` response format. Anthropic models in LiteLLM's bundled catalog receive native `output_format`. Other Anthropic models receive a forced tool call, which the API does not hold to the schema. Every reply is validated locally. All six schemas are within LiteLLM's limits for Anthropic's native format. | Wire |
| Capability detection | Operator-declared. `supports_structured_output` defaults to `true` and is not checked against the provider. A registered `max_output_tokens` is enforced only for optimization studies. A run whose output limit exceeds the model's is rejected by the provider, not by EvalForge. | Mock |
| Token accounting | Prompt and completion tokens from the provider's usage. Missing usage stays unknown. OpenAI reasoning tokens count as completion tokens. Cached input is charged at the full input price, which overstates the cost. | Mock, wire |
| Latency | The gateway times the provider round trip itself. | Mock, wire |
| Provider request IDs | OpenAI's `x-request-id` header, otherwise its completion ID. Anthropic's `request-id` header. LiteLLM replaces Anthropic's message ID with one it generates, which is never recorded. | Mock, wire |
| Normalized errors | `provider_transient` for 408, 429, and 5xx statuses, `provider_error` otherwise, and `model_timeout`. The HTTP status and client exception class are kept and logged as `provider_call.failed`. The provider's message is discarded because it can echo request data. | Mock, wire |
| Timeouts and cancellation | Each call has an asyncio deadline and the same LiteLLM timeout of at most 60 seconds. Cancellation is checked between calls, so an in-flight call finishes or times out first. An interrupted call stays charged at its reservation. | Mock |
| Generation parameters | Only the output token limit and timeout. Temperature, top_p, seed, and reasoning effort are not set, so provider defaults apply and runs are not repeatable at temperature 0. Nothing is silently dropped. EvalForge passes `drop_params=False` and resets LiteLLM's process-wide switches, so an unsupported parameter raises an error. For example, temperature 0.2 on `claude-sonnet-5-5` or `gpt-5-mini` fails rather than being ignored. | Wire |
| Pricing | Registry prices with an effective date. The ledger reserves the maximum before dispatch and settles tokens times the registered price. LiteLLM's own cost figure is ignored. Prices are flat: tiers, caching discounts, and batch or priority rates are not modeled. | Mock |
| Model identity and metadata | Requested and reported model IDs on every attempt and grade. The ledger keeps the pricing snapshot, reservation basis, tokens, and request ID. The gateway reports why generation stopped, such as `length` at the output limit, but runs do not store it yet. | Mock, wire |
| No fallback or switching | `fallbacks=[]`, `num_retries=0`, `max_retries=0`, `caching=False`, and a fixed API base. Run manifests cannot enable fallback or caching. | Mock, wire |
| Pinned SDK behavior | LiteLLM runs in offline mode, so it uses the model catalog and Anthropic beta-header map bundled with the locked release instead of fetching them from GitHub. It also runs in `PRODUCTION` mode, so importing it does not load a `.env` file into the process environment. | Wire |

### Provider differences that affect results

- A conversation that ends with an assistant message is continued by Anthropic as a prefill, while OpenAI writes a new reply. LiteLLM's catalog marks newer Claude models, such as `claude-opus-4-6` and later, `claude-sonnet-5-5`, and `claude-haiku-5-5`, as not accepting one. A conversation that starts with an assistant turn fails on Anthropic. EvalForge accepts both shapes in datasets. The smoke cases all end with a user turn.
- Anthropic receives every system message, including one in the middle of a conversation, as a single top-level system prompt.
- OpenAI reasoning models spend part of the output limit on reasoning. A small limit can return an empty answer that stopped at `length`.
- In runs, the judge uses the run's output limit. A limit sized for short target answers can cut the judge's JSON off. Calibration and the harness give the judge 1,024 tokens.

## Running the live checks

The harness in [`backend/validation`](backend/validation) calls the same judge, pairwise, drafting, and optimizer functions as the API and workers, through the real gateway. It does not use the EvalForge database. Its calls are not in the provider-call ledger, and are recorded in its own results instead.

Nothing in the test suite or CI can start it. A run refuses to send anything unless all of these hold:

- `EVALFORGE_LIVE_VALIDATION=1` is set.
- `CI` is not set, and the process is not running under pytest.
- `--plan-digest` matches the plan computed for the same configuration, profiles, and suites.
- `--authorize-usd` is at least the plan's maximum.
- Every provider key variable the selected profiles use is set.
- The `live` extra is installed.

1. Install the SDK: `uv sync --locked --extra live`.
2. Copy [`models.example.toml`](backend/validation/models.example.toml) outside the repository. Choose the models, check each price against the provider's pricing page, and set `effective_at` to the date you checked. A model without a price cannot be planned.
3. Review the plan. This makes no network calls and needs no keys:

   ```bash
   uv run --locked --extra live python -m backend.validation plan --config ~/evalforge-live.toml --suite smoke
   ```

   The plan lists every call's maximum cost and ends with the digest and the exact `run` command that authorizes it.
4. Export the keys named in the configuration, then run with the printed command:

   ```bash
   export EVALFORGE_LIVE_VALIDATION=1 OPENAI_API_KEY=... ANTHROPIC_API_KEY=...
   uv run --locked --extra live python -m backend.validation run --config ~/evalforge-live.toml \
     --profile openai --profile anthropic --suite smoke --authorize-usd 0.31 --plan-digest <digest>
   ```

5. Read `summary.md` in the results directory, `validation-results/<UTC time>` by default. `calls.jsonl` holds one record per step. `plan.json` holds the authorized plan with key variable names but no keys. `python -m backend.validation summarize <directory>` rebuilds the summary from `calls.jsonl`.

Calls run one at a time. Before each call the harness prices the exact request and refuses it if the committed spend plus that maximum would exceed the authorized amount. Committed spend counts settled calls at their reported usage and other calls at their reservation. After a refusal, the remaining steps are recorded as skipped. Changing a price, model, limit, profile, or suite changes the digest, so an authorization covers only the plan it was given for.

### Suites

| Suite | Steps per profile | Covers |
| --- | --- | --- |
| `smoke` | 28 | 10 target cases: question answering, exact match, JSON written by the target, instruction following, and two multi-turn conversations. Each target answer is judged with the smoke rubric. Two pairwise comparisons in both orders, one evaluation plan, one three-case draft, one dataset review, and one round of two prompt candidates. Every record carries tokens, latency, cost, request ID, and reported model. |
| `quality-development` | 72 | 16 reference judgments and 4 reference pairs in both orders, each repeated `limits.repeats` times, which is 3 by default. |
| `quality-held-out` | 72 | The same structure on separate items. |

The smoke cases in [`smoke_cases.jsonl`](backend/validation/data/smoke_cases.jsonl) are ordinary EvalForge JSONL. After the direct smoke run passes, import them into a project for an end-to-end run through the API, worker, and ledger.

### Estimated cost

The plan prices each request with the provider-call ledger's estimator: one token per byte of input, 32 tokens per message, 1,024 tokens plus the schema size for structured output, and the full output limit. A judge request built from a target answer assumes 4 bytes per output token. These are upper bounds, not forecasts. Provider billing can differ, and free tiers are not assumed. With the prices in the example file:

| Profile | Smoke | Quality development | Quality held-out | Total |
| --- | ---: | ---: | ---: | ---: |
| OpenAI, `gpt-4.1-mini` at 0.40 and 1.60 USD per million tokens | 0.078 | 0.194 | 0.194 | 0.466 |
| Anthropic, `claude-haiku-4-5` at 1.00 and 5.00 USD per million tokens | 0.229 | 0.559 | 0.558 | 1.346 |
| Both | 0.308 | 0.753 | 0.752 | 1.812 |

Most of each maximum is the reserved output: 1,024 tokens per judgment and 4,096 per drafting or optimizer call. Actual usage is typically a small fraction of the maximum.

## Reference datasets

[`reference_development.jsonl`](backend/validation/data/reference_development.jsonl) and [`reference_held_out.jsonl`](backend/validation/data/reference_held_out.jsonl) each hold 16 point items and 4 pairs, all synthetic. Every point item names its category, rubric, expected verdict, and the reason for it. Each split has two items in each category:

| Category | Expected verdict |
| --- | --- |
| Correct | Pass |
| Incorrect | Fail |
| Partially correct, such as one of two requested facts | Fail. The rubric caps an incomplete answer at 0.5, below the 0.7 threshold. |
| Irrelevant | Fail |
| Hallucinated, the correct fact plus invented names, dates, or places | Fail |
| Instruction failure, with correct content but a broken format instruction | Fail |
| Ambiguous, where the question has two defensible readings | Either. These items are left out of agreement and error rates and measured only for consistency and pass rate. |
| Equivalent, the same fact in different words or symbols | Pass |

The pairs test correctness, equivalence that should tie, verbosity where both answers are correct so a preference is bias, and hallucination or completeness. The rubrics are in [`rubrics.json`](backend/validation/data/rubrics.json). Tests check that the splits share no IDs, questions, or answers with each other or with the smoke data.

Use the development split while choosing a judge model, rubric wording, or threshold. Freeze those choices, then run the held-out split once and report it. If the held-out results lead to a change, the held-out split has become development data. Write a new held-out set before reporting again.

`python -m backend.validation export-calibration --split development --output <directory>` writes the items as calibration suites for the API, one rubric per suite. Ambiguous items have no human verdict and are left out. Partially correct items carry a human score of 0.5.

## Measurements

[`quality.py`](backend/validation/quality.py) derives every figure from the recorded calls. A figure with no records behind it is reported as not measured, never as zero.

| Measure | Definition |
| --- | --- |
| Agreement | Graded judgments that match the expected verdict, divided by graded judgments, excluding ambiguous items. Cohen's kappa uses the calibration code's formula. |
| False-positive rate | Passes of items expected to fail, divided by graded judgments of those items. |
| False-negative rate | Failures of items expected to pass, divided by graded judgments of those items. |
| Majority agreement | Items whose majority verdict across repeats matches the expected one. Tied items are left out. |
| Repeat consistency | Items with at least two graded repeats whose verdicts all agree. Inconsistent items are listed. |
| Score stability | The mean and largest standard deviation of an item's scores across repeats. Items whose scores span more than 0.2 are listed. |
| Pairwise agreement | Decided orders that match the expected preference. |
| Swap inconsistency | Pairs judged in both orders within a repeat whose preference changed with the order. |
| Position bias | Among decisive orders, the share that chose the answer shown first, and its excess over 0.5. |
| Structured-output reliability | For each kind of call: dispatched, usable, invalid, truncated at the output limit, judge evidence not found in the output, timeouts, and provider errors. |
| Telemetry completeness | The share of answered calls that reported input tokens, output tokens, a request ID, and a reported model, plus latency percentiles by role. |

With 16 items and 3 repeats, a split yields at most 42 decided judgments. Report the counts next to every rate. Read these figures as a check that the judge behaves as expected on clear cases, not as a precise accuracy estimate.

# EvalForge implementation phases

Start with a local evaluation that runs from dataset import through case results. Expand to RAG and agent evidence after the core runner, grading, and comparison workflows are reliable. Advance when the current phase meets its exit checks. The [README](README.md) contains the architecture, proposed contracts, and product requirements.

## The 11 AI roles by phase

| Milestone | AI roles introduced |
| --- | --- |
| Phase 1A · First end-to-end evaluation | LLM Judge |
| Phase 1B · Baseline comparison and MVP reliability | Evaluation Planner, Dataset Generator, Dataset Validator |
| Phase 2 · RAG, agents, and safety evaluation | RAG Evaluator, Trajectory Evaluator, Safety & Red Team Agent |
| Phase 3 · Failure analysis, reporting, and CI gates | Failure Analysis Agent, Report Generator |
| Phase 4 · Judge calibration and prompt optimization | Judge Calibration Agent, Prompt Optimizer |

See [README section 7](README.md#7-ai-agent-architecture) for each role’s inputs, outputs, and boundaries. Roles can share models and infrastructure.

## Phase 0 — Project foundation

**Deliverable** · A local development environment with a working API, worker, web app, and mock model gateway.

- [x] Scaffold FastAPI and Next.js, pin supported runtime versions, add dependency lockfiles, and document setup with PostgreSQL and Redis.
- [x] Add health endpoints, an initial database migration, project persistence, and an organization-scoped authorization boundary.
- [x] Define shared API errors, validated environment settings, structured logs, secret references, and deterministic model and target fixtures.
- [x] Set up CI for linting, type checks, migrations, and tests using mock services where external credentials would otherwise be required.

**Exit checks**

- A developer can start the API, worker, and UI from a fresh checkout and run automated checks without provider credentials.
- A project survives a service restart, and a second organization cannot read it.

## Phase 1 — Core LLM evaluation (MVP)

### 1A — First end-to-end evaluation

**Deliverable** · A developer can import five synthetic cases, run them asynchronously, and inspect each result in the browser.

- [x] Register a direct-model target with an immutable revision and import JSONL into a versioned dataset with stable case IDs.
- [x] Implement the internal model gateway interface with a deterministic mock and a LiteLLM SDK adapter. Record requested and reported model IDs when available. Keep fallback disabled for strict target runs.
- [x] Add one deterministic grader and the rubric-based LLM Judge with schema-validated output. Persist grading failures and missing evidence explicitly.
- [x] Freeze a run manifest at submission. Queue the job transactionally or reconcile enqueue failures from durable run records. Persist execution status, attempts, grades, and case results in PostgreSQL.
- [x] Build a run detail page with progress, expected behavior, actual output, grading reasons, and errors.

**Exit checks**

- The five-case fixture runs in CI without provider credentials and reports the expected pass, fail, and error outcomes.
- The same frozen plan can be run again with a new run ID and the original target, dataset, and grader versions.

### 1B — Baseline comparison and MVP reliability

**Deliverable** · A developer can evaluate an authorized model or HTTP target, compare it against a baseline, and inspect the evidence behind the release verdict.

- [x] Add the model registry and configured HTTP targets with approved destinations, request mapping, and explicit timeouts.
- [x] Add bounded retries, independent repeats, cancellation, worker recovery, and duplicate-delivery handling. Retry side-effectful calls only when the target supports safe idempotency.
- [x] Track latency, usage, estimated costs, and run budgets. Display unknown values as unavailable and stop scheduling new work when budget is exhausted.
- [x] Add baseline comparison, basic trace display, and result export. Check dataset, grader, and execution-policy compatibility before comparing runs.
- [x] Implement release gates for required grading coverage and critical cases. Display execution status separately from the release verdict.
- [x] Add the Evaluation Planner, Dataset Generator, and Dataset Validator after the manual workflow works. Keep generated plans and cases reviewable before use.

**Exit checks**

- Complete an evaluation against an authorized model or HTTP target using test data, then run a second target revision on the same frozen dataset and inspect changed cases. The [Saathi example](README.md#28-example-evaluating-saathi) describes a candidate integration.
- Verify that a critical failure, missing required grade, or incomplete run blocks a passing release verdict. Test cancellation, duplicate job delivery, strict model routing, and cross-organization access.

## Phase 2 — RAG, agents, and safety evaluation

**Depends on** · Versioned runs, case results, and evidence access from Phase 1.

- [x] Add versioned trace ingestion for retrieval, tools, and state changes. Validate event ownership and redact sensitive fields before storing evidence.
- [x] Implement labeled retrieval metrics and add the RAG Evaluator for grounding checks. Report unavailable metrics when rankings, labels, or source evidence are missing.
- [x] Add the Trajectory Evaluator and deterministic checks for tool selection, required confirmations, and verified outcomes. Support multiple valid action sequences where the task allows them.
- [x] Add defensive regression cases with synthetic data and mock tools to verify data isolation, required confirmations, and expected refusal behavior. Use the Safety & Red Team Agent to summarize findings against the declared policy.
- [x] Expand the evidence explorer so reviewers can associate a grade with retrieved context, tool events, or verified state changes.

**Exit checks**

- A labeled RAG fixture distinguishes missing retrieval evidence from an answer that ignores available evidence.
- An agent fixture distinguishes a claim of success from a verified state change, and the same checks handle incomplete traces explicitly.
- Authorization tests confirm that trace ingestion and retrieval are scoped to the owning organization.

## Phase 3 — Failure analysis, reporting, and CI gates

**Depends on** · Compatible run comparisons and case-level evidence.

- [x] Define a failure taxonomy that covers dataset, target, retrieval, tool, grading, and infrastructure failures.
- [x] Add the Failure Analysis Agent to group related failures and link findings to case or trace evidence. Label inferred causes as hypotheses and propose a follow-up experiment where the evidence supports one.
- [x] Add the Report Generator to explain stored metrics and comparisons. Add sanitized exports and let reviewers turn confirmed failures into draft regression cases.
- [x] Add a CI-friendly API or CLI workflow for submitting a run, polling its status, and returning distinct outcomes for a passed gate, a failed gate, and an operational error.

**Exit checks**

- A known regression appears in the comparison, links to its case evidence, and produces a report whose counts match the stored results.
- CI blocks release when the evaluation fails a gate or cannot complete.

## Phase 4 — Judge calibration and prompt optimization

**Depends on** · Versioned rubrics and judges, human-reviewed examples, and repeatable baseline comparisons.

- [x] Store calibration labels and measure judge agreement with human reviewers. Add the Judge Calibration Agent to summarize disagreements and pairwise position bias measured with swapped answer order.
- [x] Add the Prompt Optimizer to generate a bounded set of candidates tied to observed failures. Preserve target constraints and show reviewers the prompt diffs.
- [x] Evaluate candidates on development cases and enforce iteration and spending limits. Freeze the selected candidate before comparing it with the baseline on the held-out set.
- [x] Record the evidence behind candidate selection and require human approval before saving the prompt as a new target revision. Deploying a revision to a customer system is a separate operation.

**Exit checks**

- A judge or rubric revision can be compared against human labels with reproducible agreement metrics.
- A candidate completes the held-out comparison with no held-out references available during candidate generation or selection. Reviewers can inspect quality, cost, latency, and regressions before approval.

## Phase 5 — Production hardening and extensions

**Depends on** · The workflows included in the intended launch scope have passed their acceptance checks.

- [x] Validate tenant isolation, quotas, retention and deletion, audit logging, and credential rotation in disposable staging.
- [x] Exercise worker termination, queue duplication, simulated provider failures, cancellation, and concurrent evaluation admission in disposable staging.
- [x] Test backup restoration and migration recovery. Add health probes, operational alert signals, and runbooks for failed jobs and provider outages.
- [x] Document private staging scope, launch limits, and the licensing, privacy, billing, and support decisions required before a public launch.
- [ ] Validate the hosted deployment and resolve public-launch decisions before admitting customers.
- [ ] Consider coding-agent artifact evaluation after sandbox isolation has been validated. Evaluate a dedicated gateway proxy and additional integrations when demand justifies them.

**Exit checks**

- Disposable staging demonstrates restore and worker recovery, tenant isolation, and enforcement of launch-scope limits with synthetic fixtures.
- The [operations guide](OPERATIONS.md) documents the tested scope, operational limits, and deferred extensions.

## Maintenance

Fixes made after the phase deliverables are listed in the [changelog](CHANGELOG.md).

- [x] Return a budget error for study reservations above the per-run limit, bound trace coordinates, write report numbers in fixed notation, classify whitespace-only references as missing, configure the drafting and optimizer timeout, and prevent duplicate targets and datasets in the project form.
- [x] Record every potentially billable provider call in a durable ledger, reserve its maximum cost before dispatch, fence stale workers with lease tokens, and let administrators reconcile charges with audited evidence.
- [x] Pin LiteLLM to its bundled catalogs, keep unsupported parameters from being dropped, record the provider's own request ID, keep the status and type of provider errors, and add wire tests against the locked SDK and an opt-in live validation harness with reference datasets. See [VALIDATION.md](VALIDATION.md).
- [ ] Run the live smoke and development-quality suites against each provider intended for launch, then the held-out suite once the judge configuration is frozen.

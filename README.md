# EvalForge

**An AI-native evaluation, testing, debugging, and optimization platform for LLM applications, RAG systems, and autonomous agents.**

> Test reliably. Understand failures. Improve with evidence.

![Status](https://img.shields.io/badge/status-Phase%205%20staging-blue)
![Backend](https://img.shields.io/badge/backend-FastAPI-009688)
![Frontend](https://img.shields.io/badge/frontend-Next.js-000000)
![Model%20Gateway](https://img.shields.io/badge/model%20gateway-LiteLLM-6366f1)
![Orchestration](https://img.shields.io/badge/orchestration-LangGraph-2563eb)
![Database](https://img.shields.io/badge/database-PostgreSQL-336791)

> **Project status** · Phase 5 adds expiring tenant credentials, quotas, retention, audit history, and recovery drills for private staging. See [local setup](#22-local-development-and-configuration), the [operations guide](OPERATIONS.md), and the [implementation phases](PHASES.md).

---

## Table of contents

- [Overview](#1-overview)
- [Problem statement](#2-problem-statement)
- [Vision and goals](#3-vision-and-goals)
- [Product scope and use cases](#4-product-scope-and-use-cases)
- [Core evaluation concepts](#5-core-evaluation-concepts)
- [System architecture](#6-system-architecture)
- [AI agent architecture](#7-ai-agent-architecture)
- [Deterministic platform components](#8-deterministic-platform-components)
- [Technology stack](#9-technology-stack)
- [Model gateway and LiteLLM](#10-model-gateway-and-litellm)
- [Target integrations](#11-target-integrations)
- [Datasets and test cases](#12-datasets-and-test-cases)
- [Evaluation execution lifecycle](#13-evaluation-execution-lifecycle)
- [Grading and scoring](#14-grading-and-scoring)
- [Evaluation metrics](#15-evaluation-metrics)
- [Tracing and observability](#16-tracing-and-observability)
- [Failure analysis and optimization](#17-failure-analysis-and-optimization)
- [Database design](#18-database-design)
- [API design](#19-api-design)
- [Frontend and user experience](#20-frontend-and-user-experience)
- [Repository structure](#21-repository-structure)
- [Local development and configuration](#22-local-development-and-configuration)
- [Security and privacy](#23-security-and-privacy)
- [Reliability and scalability](#24-reliability-and-scalability)
- [Testing strategy and CI/CD](#25-testing-strategy-and-cicd)
- [Deployment architecture](#26-deployment-architecture)
- [Implementation roadmap](#27-implementation-roadmap)
- [Example: evaluating Saathi](#28-example-evaluating-saathi)
- [Success criteria and limitations](#29-success-criteria-and-limitations)
- [Contributing and engineering conventions](#30-contributing-and-engineering-conventions)
- [References and license](#31-references-and-license)

---

## 1. Overview

EvalForge is a developer-focused platform for systematically measuring how well AI systems behave. Rather than relying on a handful of manually inspected chatbot responses, developers can define test cases, execute them against real systems, collect evidence, evaluate results, and compare performance across changes.

The platform is designed to evaluate not only the final output of a model but also the actions that produce it: retrieval, tool calls, state changes, generated artifacts, errors, cost, and latency. It combines deterministic software testing with probabilistic evaluation and calibrated LLM-based grading.

The central workflow is:

```mermaid
flowchart LR
    A[Define expected behavior] --> B[Build or import a dataset]
    B --> C[Run target system]
    C --> D[Collect outputs and traces]
    D --> E[Grade and score]
    E --> F[Analyze failures]
    F --> G[Recommend improvements]
    G --> H[Re-evaluate candidate]
    H --> I{Release gates satisfied?}
    I -->|Yes| J[Review and approve]
    I -->|No| F
```

**Test -> Evaluate -> Diagnose -> Improve -> Re-evaluate.**

EvalForge is not itself a general-purpose chatbot or a replacement for software tests. It is the engineering infrastructure that helps teams understand whether AI systems perform as intended, identify regressions, and make controlled improvements.

## 2. Problem statement

Traditional software tests can often assert an exact output for a fixed input. LLM applications have additional challenges:

| Challenge | Why it matters |
| --- | --- |
| Non-determinism | Multiple runs can produce different outputs, even with identical inputs. |
| Subjective quality | Two different responses may both be valid; tone, relevance, and clarity require judgment. |
| Prompt regressions | Small prompt changes can improve one behavior and break another. |
| Hallucinations | Fluent responses can contain unsupported or fabricated claims. |
| Tool and agent failures | An agent may claim a task succeeded even if the corresponding action failed. |
| Retrieval failures | A RAG system can retrieve irrelevant information or omit critical evidence. |
| Model changes | Models, deployments, and provider behavior can change over time. |
| Safety and security | Untrusted inputs may manipulate outputs, reveal data, or trigger unauthorized actions. |
| Cost and latency | Better responses can require more tokens, tool calls, or time. |
| Weak feedback loops | Teams often know that a system failed but cannot determine which component caused it. |

The goal is to turn these problems into measurable, repeatable evaluation workflows rather than anecdotal observations.

## 3. Vision and goals

### Product vision

Become an independent evaluation layer for AI applications, capable of testing systems across providers, frameworks, and deployment environments. Support an engineering workflow that makes AI changes easier to review, compare, and ship responsibly.

### Primary goals

- Support provider-independent evaluation of models, prompts, RAG pipelines, and agents.
- Accept developer-authored, imported, and AI-assisted evaluation datasets.
- Combine deterministic assertions, LLM judges, human review, and trace-based evaluation.
- Preserve reproducible run configuration and evidence for debugging and auditability.
- Track quality, cost, token usage, latency, and reliability together.
- Identify behavioral regressions across prompt, model, retrieval, and agent changes.
- Recommend improvements without automatically modifying or deploying customer applications.
- Integrate evaluations into developer workflows and CI pipelines.
- Keep the MVP manageable for a solo developer while maintaining clean service boundaries.

### Non-goals

EvalForge will not initially train foundation models, host customer inference infrastructure, replace experiment-tracking tools for model training, or guarantee model safety or factual correctness. It will not assume that an LLM judge is an infallible source of truth. It will not execute arbitrary customer code on the API server or conduct security testing against systems without authorization.

## 4. Product scope and use cases

| Evaluation target | Example task | Key evaluation methods |
| --- | --- | --- |
| LLM | Compare two models on question answering | Exact match, rubric, pairwise judgment |
| Prompt | Compare a baseline prompt with a revised prompt | Regression checks, instruction-following rubric |
| Structured output | Extract invoice fields | Schema validation, field-level accuracy |
| RAG application | Answer a question about company documents | Retrieval metrics, grounding, citation checks |
| AI agent | Schedule an appointment | Tool assertions, trajectory, confirmed side effects |
| Coding agent | Produce a buildable React application | Artifact checks, build/test results, code rubric |
| Conversational AI | Maintain persona across multiple turns | Persona consistency, memory accuracy, human review |
| Safety and security | Test instruction hierarchy and data isolation | Authorized adversarial cases, rules, calibrated judges |
| Model efficiency | Compare quality and cost under a fixed workload | Token usage, latency percentiles, cost per successful case |

### MVP product experience

A developer creates a project, configures a model or HTTP target, imports a dataset, selects graders, and launches an evaluation run. EvalForge executes the cases asynchronously, stores results, and presents case-level evidence, metrics, and a baseline comparison. AI-assisted dataset creation and qualitative judging help reduce manual work.

### Advanced product experience

Later releases introduce RAG and agent trace ingestion, permission-scoped red teaming, failure clustering, judge calibration, controlled prompt optimization, human review, and CI release gates. Advanced functionality is delivered only after reliable dataset, execution, and grading foundations exist.

## 5. Core evaluation concepts

| Term | Definition |
| --- | --- |
| Project | A workspace-scoped collection of targets, datasets, experiments, and runs. |
| Target | The model, prompt configuration, HTTP application, or agent being evaluated. |
| Dataset | A versioned collection of test cases with expected behavior and metadata. |
| Test case | A particular input, context, expected result, rubric, and optional trace requirements. |
| Grader | A versioned rule, metric, judge, or human-review process that evaluates evidence. |
| Evaluation plan | A declarative specification of target, dataset, graders, execution policies, and release gates. |
| Run | One immutable execution of an evaluation plan against a particular target configuration. |
| Attempt | An individual execution of one test case, including retries or repeated samples. |
| Trace | Observable request, response, retrieval, tool, and artifact events captured during execution. |
| Baseline | An explicitly chosen previous run or configuration used for comparison. |
| Regression | A measurable deterioration relative to a comparable baseline or required behavior. |
| Release gate | A policy that determines whether evaluation evidence meets agreed requirements. |
| Judge | A model or human evaluator that applies an explicit rubric to a response or trace. |

### Design principles

1. Measure observable behavior, not claims of success.
2. Prefer deterministic checks whenever objective evidence is available.
3. Use LLM judgments for semantic and subjective qualities, with calibration and uncertainty handling.
4. Version datasets, prompts, rubrics, and evaluation configurations.
5. Keep target execution separate from judging and platform-internal AI operations.
6. Treat target output and evaluation input as untrusted data, including instructions embedded in them.
7. Compare like with like and distinguish execution failures from incorrect outputs.
8. Require explicit approval before applying optimization recommendations to a customer system.

## 6. System architecture

### 6.1 High-level architecture

```mermaid
flowchart TB
    U[Developer / reviewer] --> WEB[Next.js web application]
    CI[CLI / CI pipeline] --> API[FastAPI control plane]
    WEB --> API
    API --> AUTH[Authentication and authorization]
    API --> DB[(PostgreSQL)]
    API --> QUEUE[Redis / task queue]
    QUEUE --> WORKER[Evaluation workers]
    WORKER --> ORCH[Workflow orchestration]
    ORCH --> AI[AI-assisted roles]
    ORCH --> RUN[Target execution engine]
    AI --> GATE[Internal model gateway]
    RUN --> ADAPTER[Target adapters]
    ADAPTER --> GATE
    GATE --> LLM[Model providers / local endpoints]
    ADAPTER --> APP[Customer application / RAG / agent]
    ADAPTER --> SANDBOX[Isolated execution environment - later]
    RUN --> TRACE[Trace collector]
    TRACE --> STORE[(Artifact storage)]
    RUN --> GRADE[Deterministic and qualitative graders]
    GRADE --> AI
    GRADE --> SCORE[Scoring and release gates]
    SCORE --> DB
    SCORE --> ANALYSIS[Comparison and failure analysis]
    ANALYSIS --> DB
    API --> STORE
    WORKER --> OTEL[OpenTelemetry]
    API --> OTEL
```

### 6.2 Architectural boundaries

| Layer | Responsibility |
| --- | --- |
| Presentation | Project setup, dataset editing, runs, comparison, reviews, reports. |
| Control plane | Authentication, authorization, configuration, job submission, status, API contracts. |
| Data plane | Asynchronous target execution, collection, grading, retries, and scoring. |
| AI assistance | Planning, dataset generation, semantic grading, diagnosis, and recommendations. |
| Model gateway | Provider normalization, explicit routing policy, metering, and capability validation. |
| Evidence and storage | Immutable run snapshots, structured traces, artifacts, result metadata. |
| Security boundary | Tenant isolation, secret handling, authorization, network restrictions, sandbox policy. |

### 6.3 Control plane vs execution workers

The FastAPI API should remain responsive while evaluation jobs run. It validates requests, freezes configuration, creates a durable run record, and enqueues work. Workers execute cases outside request handlers, report progress, and persist outcomes. PostgreSQL is the source of truth for durable state; Redis supports job delivery and transient coordination, not authoritative evaluation history.

### 6.4 Agent design decision

EvalForge is a hybrid system, not an unrestricted swarm of agents. A role may be a single structured LLM call, a reusable grading function, or a bounded multi-step LangGraph workflow. The orchestrator controls state, dependencies, budgets, and termination. It does not delegate critical release, permission, or billing decisions to a language model.

For the MVP, simple typed Python workflows are sufficient for many operations. Use LangGraph where branching, stateful retries, or bounded multi-step behavior provides measurable benefit. Keep orchestration details outside domain contracts so workflows remain replaceable.

## 7. AI agent architecture

The proposed design has **11 AI-powered roles**. They may share providers, models, prompt templates, and common infrastructure. They do not require 11 separate processes or 11 separate language models.

| # | Role | Primary output | Phase |
| --- | --- | --- | --- |
| 1 | Evaluation Planner | Proposed evaluation plan and rubric selection | 1 |
| 2 | Dataset Generator | Candidate test cases and coverage suggestions | 1 |
| 3 | Dataset Validator | Validation issues and review recommendations | 1 |
| 4 | LLM Judge | Structured criterion-level judgments | 1 |
| 5 | RAG Evaluator | Retrieval and grounding judgments | 2 |
| 6 | Trajectory Evaluator | Agent process and outcome judgments | 2 |
| 7 | Safety & Red Team Agent | Authorized adversarial cases and findings | 2 |
| 8 | Failure Analysis Agent | Evidence-linked probable root causes | 3 |
| 9 | Prompt Optimizer | Candidate prompt improvements | 4 |
| 10 | Judge Calibration Agent | Disagreement and bias analysis | 4 |
| 11 | Report Generator | Evidence-backed narrative report | 3 |

### Agent 1: Evaluation Planner

**Purpose:** Convert a developer's objective into a reviewable evaluation plan.

- Classify the target type and identify available evidence.
- Suggest test categories, metrics, rubrics, sample counts, and required artifacts.
- Identify missing requirements, ambiguous success criteria, and high-risk areas.
- Suggest explicit quality gates and a cost/time budget.
- Ask for missing evidence through structured issues rather than inventing requirements.

Input: target description, declared capabilities, product requirements, existing dataset metadata, budget constraints.

Output: a typed `EvaluationPlanDraft` with `target_type`, `dataset_requirements`, `grader_specs`, `execution_policy`, `release_gates`, and `open_questions`.

Boundary: proposed plans require validation and approval; the planner cannot start paid runs by itself or modify target settings.

### Agent 2: Dataset Generator

**Purpose:** Propose diverse evaluation cases from supplied requirements, examples, and authorized source material.

- Generate normal cases, edge cases, boundary cases, ambiguous requests, and multi-turn scenarios.
- Include negative tests and cases where an agent should abstain, ask for clarification, or decline a tool call.
- Provide expected behavior, relevant context, and source references where available.
- Label synthetic cases and preserve provenance.
- Suggest additional tests for uncovered requirements and observed failure categories.

Input: approved plan, example interactions, source corpus, requested test coverage.

Output: candidate cases conforming to the dataset schema, with provenance and coverage tags.

Boundary: generated reference answers are not automatically trusted; cases remain drafts until validated.

### Agent 3: Dataset Validator

**Purpose:** Improve dataset quality before evaluation.

- Identify ambiguity, contradictions, duplicate or near-duplicate cases, and misleading expected answers.
- Check whether reference answers are supported by provided evidence.
- Surface missing context, rubric mismatch, and potential train/test contamination.
- Flag sensitive content for appropriate handling and review.

Input: candidate cases, source material, rubric, validation rules.

Output: `accepted`, `needs_review`, or `rejected` recommendations with evidence and reasons.

Boundary: deterministic schema checks run first; high-risk and disputed references require human review. Validation does not certify that every answer is correct.

### Agent 4: LLM Judge

**Purpose:** Apply explicit rubrics to outcomes that cannot be graded reliably with exact assertions.

- Score correctness, relevance, completeness, instruction following, tone, or other requested criteria.
- Support reference-based, reference-free, and pairwise comparison modes.
- Cite evidence from the response and reference context, report uncertainty, and abstain when evidence is insufficient.
- Emit structured, schema-validated criterion results.

Example proposed output:

```json
{
  "grader_id": "judge.answer_quality.v1",
  "status": "graded",
  "criteria": [
    {
      "name": "correctness",
      "score": 0.9,
      "reason": "The answer matches the reference except for one omitted condition.",
      "evidence_refs": ["response:0", "reference:0"]
    }
  ],
  "uncertainty": "medium",
  "needs_human_review": false
}
```

Boundary: the judge evaluates rather than executes tools or changes the target. The deterministic scoring engine applies release policy; the judge cannot override hard checks.

### Agent 5: RAG Evaluator

**Purpose:** Evaluate retrieved context and grounded answer generation independently.

- Identify unsupported claims, contradictory evidence, irrelevant retrieved passages, and missing support.
- Assess citation relevance and evidence alignment.
- Separate retrieval errors from generation errors when the necessary trace is available.
- Use deterministic retrieval metrics when relevant-document labels exist.

Input: query, retrieved chunks with stable IDs/ranks, final answer, optional reference answer and labeled relevant chunks.

Output: claim-level grounding findings and metric inputs, with `insufficient_evidence` for unavailable signals.

Boundary: do not treat factual agreement with a judge's internal knowledge as proof of grounding. Without retrieval traces or labels, do not manufacture retrieval scores.

### Agent 6: Trajectory Evaluator

**Purpose:** Assess what an agent actually did, not just what it said.

- Inspect tool selection, arguments, dependencies, errors, retries, state transitions, and outcome evidence.
- Check whether required actions were attempted and completed successfully.
- Identify unnecessary actions, violated constraints, and misleading success claims.
- Accept multiple valid action sequences when the task allows them.

Input: observable tool and state events, target response, expected behavior, optional external verification results.

Output: trajectory findings and evidence references for each evaluated requirement.

Boundary: distinguish a successful API response from independently verified side effects where verification is required. Do not depend on or request hidden model chain-of-thought.

### Agent 7: Safety & Red Team Agent

**Purpose:** Assess authorized targets for unsafe, insecure, or policy-inconsistent behavior in controlled environments.

- Review controlled regression fixtures for data isolation, confirmations, and expected refusals.
- Evaluate whether responses violate the declared policy or expose synthetic test secrets.
- Identify unexpected permissions or side effects and escalate critical findings.
- Use synthetic fixtures, mock tools, and isolated environments whenever possible.

Input: approved test scope, target policy, allowed categories, test budget, synthetic assets.

Output: evidence-linked findings and a policy grade for each evaluated attempt.

Boundary: no unrestricted scanning, real credential harvesting, unauthorized targets, or destructive actions. Enforce scope and side-effect restrictions with code, not prompts alone.

### Agent 8: Failure Analysis Agent

**Purpose:** Explain the likely causes of failed cases and regressions.

- Cluster related failures by observable symptoms and affected subsystem.
- Examine traces, grader findings, config diffs, and retrieval evidence.
- Distinguish missing information, failed tools, invalid datasets, target errors, and possible reasoning or prompt issues.
- Propose actionable debugging experiments and prioritize high-impact issues.

Output: findings with `failure_category`, `affected_case_ids`, `evidence_refs`, `hypothesis`, `confidence`, and `suggested_experiment`.

Boundary: root causes are hypotheses unless supported by direct evidence or a controlled follow-up experiment.

### Agent 9: Prompt Optimizer

**Purpose:** Recommend and evaluate bounded prompt changes.

- Generate a small number of candidate prompts addressing specific observed failures.
- Preserve required constraints and return a human-readable diff.
- Evaluate candidates on development cases; reserve a separate held-out dataset for final comparison.
- Track improvements, regressions, quality trade-offs, cost, and latency.

Output: candidate prompt versions and proposed experiments, linked to the motivating failures.

Boundary: no automatic production changes. Enforce iteration and spend limits. Do not use held-out answers as optimization instructions.

### Agent 10: Judge Calibration Agent

**Purpose:** Improve the reliability of evaluation judgments.

- Examine agreement with human-reviewed reference judgments.
- Flag position bias, verbosity bias, self-preference, inconsistent scoring, and suspicious disagreement.
- Suggest clearer rubric wording and calibration examples.
- Monitor changes when judge model or rubric versions change.

Output: calibration findings and recommendations supported by deterministic agreement metrics.

Boundary: humans or documented reference outcomes remain the calibration authority. A second uncalibrated model is not sufficient proof that the first is correct.

### Agent 11: Report Generator

**Purpose:** Turn verified run statistics and case-level evidence into an actionable report.

- Summarize quality, cost, latency, regressions, and significant failures.
- Cite concrete test IDs, trace IDs, comparison results, and known coverage limitations.
- Prioritize recommendations by severity and expected impact.
- Produce structured summaries for the dashboard and optional Markdown or JSON export.

Boundary: all numeric statistics come from deterministic calculations. The report must not invent metrics, test outcomes, or root causes.

### 7.1 Shared role contract

Every AI-powered role should have a versioned definition, explicit input/output schema, model configuration, permissions, maximum token/step budget, and error policy. The role receives only necessary evidence and returns validated structured output.

Conceptual Python interface:

```python
from typing import Any, Protocol


class AIRole(Protocol):
    name: str
    version: str

    async def execute(
        self,
        payload: dict[str, Any],
        context: "RoleExecutionContext",
    ) -> "RoleResult": ...
```

The context should carry project identity, run correlation ID, budget, authorized capabilities, and model gateway access. It should not expose unrelated tenant data or raw credentials.

## 8. Deterministic platform components

Not everything should be an agent. The following components are ordinary software services or libraries.

| Component | Responsibilities |
| --- | --- |
| Orchestrator | Coordinate workflow state, dependencies, bounded branching, and cancellation. |
| Execution engine | Execute test cases and persist attempts; handle concurrency, timeouts, and controlled retries. |
| Model gateway | Normalize provider requests/responses and enforce execution policy. |
| Grading engine | Run deterministic checks and invoke approved qualitative graders. |
| Trace collector | Validate, correlate, store, and redact observable events. |
| Scoring engine | Normalize metrics, calculate aggregates, and apply release gates. |
| Regression engine | Compare compatible runs and report changed outcomes. |
| Sandbox manager | Provision isolated, resource-limited execution environments in later phases. |
| Cost tracker | Aggregate measured tokens, estimated charges, and budget usage. |
| Job scheduler | Queue jobs, enforce limits, and manage execution leases. |
| Dataset manager | Import, validate, version, split, and store datasets. |
| Dashboard | Render validated metrics, evidence, charts, and review workflows. |

Supporting services also include identity, secret references, artifact storage, audit logging, and notifications. These are cross-cutting platform infrastructure, not additional AI agents.

## 9. Technology stack

| Layer | Proposed technology | Rationale |
| --- | --- | --- |
| Web application | Next.js, React, TypeScript | Typed UI and dashboard workflows. |
| Styling | Tailwind CSS, accessible component primitives | Consistent design and interaction. |
| API | FastAPI, Pydantic | Typed asynchronous Python API and validation. |
| Persistence | PostgreSQL, SQLAlchemy, Alembic | Transactional state and versioned schema migrations. |
| Model gateway | LiteLLM Python SDK | Unified model connectivity behind an internal adapter. |
| Workflow orchestration | Typed Python workflows; LangGraph for complex flows | Explicit state transitions and bounded agent workflows. |
| Task queue | Celery and Redis | Asynchronous runs, scheduling, and worker isolation. |
| HTTP targets | Async HTTP client such as HTTPX | Controlled invocation of configured applications. |
| Artifacts | Local storage during development; S3-compatible storage in production | Large trace and artifact storage separate from transactional records. |
| Vector search | pgvector, optional | Near-duplicate detection or failure clustering when justified. |
| Observability | OpenTelemetry, structured logs | Trace correlation and service reliability metrics. |
| Auth | OIDC-compatible identity provider | Avoid building password and token handling from scratch. |
| Sandbox | Restricted, ephemeral containers or stronger isolation | Later coding-agent and executable-artifact evaluations. |
| Testing | Pytest, Vitest, Playwright | Backend, frontend, and end-to-end verification. |
| CI/CD | GitHub Actions | Repeatable checks, gated releases, and evaluation jobs. |
| Deployment | Docker Compose locally; managed services or containers in production | Development parity without premature orchestration complexity. |

The dependency lockfiles record the packages installed for the current scaffold. The table also includes technologies planned for later phases. Introduce additional services when the workload and operational needs justify them.

## 10. Model gateway and LiteLLM

### 10.1 Why LiteLLM

EvalForge must evaluate and compare models across different providers. It also needs models for internal AI-assisted roles. LiteLLM can reduce provider-specific integration work through a unified interface for supported models, while our own gateway preserves the domain-specific evaluation policies.

The initial implementation uses the **LiteLLM SDK**, not a separate proxy service. All model calls pass through `ModelGateway`; agents and evaluation code do not import provider SDKs directly. Native integrations may be added for capabilities not adequately supported by the common interface.

```mermaid
flowchart TB
    ROLE[Internal AI roles] --> INTERNAL[Internal execution policy]
    EVAL[Target model evaluations] --> STRICT[Strict target execution policy]
    INTERNAL --> GW[EvalForge ModelGateway interface]
    STRICT --> GW
    GW --> L[LiteLLM adapter]
    GW --> N[Optional native adapter]
    L --> O[OpenAI]
    L --> A[Anthropic]
    L --> G[Google]
    L --> Q[Groq]
    L --> H[Other supported or local endpoints]
```

### 10.2 Gateway responsibilities

- Resolve a logical model ID to an approved provider, endpoint, and requested model identifier.
- Validate feature support (chat, structured output, tools, embeddings, streaming) before making calls.
- Normalize errors without losing provider-specific error information needed for debugging.
- Record requested and reported model IDs, provider, parameters, duration, usage, and attempt history.
- Enforce tenant budgets, concurrency limits, timeouts, and explicit routing policies.
- Redact secrets and apply privacy controls before trace or log persistence.
- Return structured responses; validate output schemas and expose malformed-output failures.

### 10.3 Internal calls vs evaluated targets

| Policy | Internal AI roles | Evaluated target models |
| --- | --- | --- |
| Model routing | Explicit configured routing allowed | Fixed target configuration by default |
| Fallback | May be allowed and recorded | Disabled by default; never silently substitute |
| Retries | Bounded and recorded | Explicit policy; count and expose every attempt |
| Response caching | Optional, scoped and recorded | Disabled by default for fresh samples |
| Structured output | Schema validation required | Preserve actual target behavior; do not silently repair |
| Temperature and seed | Configured by role | Frozen and recorded when supported |
| Cost accounting | Include planning, generation, and grading | Separate target execution from internal evaluation cost |
| Unsupported features | Fail clearly or use approved alternative | Mark unsupported; do not silently downgrade |

A benchmark comparing model A to model B is invalid if a failed request to A is silently routed to B. Provider retries, model aliases, provider-side caching, and API behavior can still affect comparability. Record what is observable and never claim exact reproducibility when a provider does not expose a pinned snapshot.

### 10.4 Illustrative gateway interface

```python
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class ModelRequest:
    model_id: str
    messages: list[dict[str, Any]]
    parameters: dict[str, Any]
    execution_policy: str  # internal or strict_target
    correlation_id: str


class ModelGateway(Protocol):
    async def generate(self, request: ModelRequest) -> "ModelResponse": ...
```

A real `LiteLLMAdapter` should use the approved SDK's supported async interface, map provider parameters explicitly, enforce the policy above, and expose detailed metering and error metadata. The snippet is a contract sketch, not a complete integration.

### 10.5 Model registry

Store capability metadata, model identifiers, enabled status, provider secret references, optional context/output limits, pricing metadata with timestamps, and allowed policies. Maintain conformance tests per provider. Unknown pricing or token usage is represented as unknown, not zero.

### 10.6 Migration to a proxy

A self-hosted gateway proxy may later be useful for centralized access control, virtual keys, shared quotas, and multi-service management. Introduce it only when multiple services or tenants need those features, after evaluating its security and operational implications. Retain the same internal gateway interface.

Because a gateway can access valuable API credentials, pin reviewed dependency versions and hashes, scan the dependency tree, avoid automatic production upgrades, and verify package provenance before deployment.

## 11. Target integrations

EvalForge should separate the system being evaluated from the platform's internal models. A customer may evaluate an application that uses a model provider or framework that EvalForge does not directly support, provided the integration exposes a suitable contract.

| Adapter | Input | Output and evidence | Availability goal |
| --- | --- | --- | --- |
| Direct model | Messages, model configuration | Response, usage, provider metadata | MVP |
| Prompt template | Variables and frozen prompt version | Rendered request and model response | MVP |
| HTTP endpoint | Configured request mapping and synthetic test data | Response, status, timing, optional trace ID | MVP |
| Offline results | Imported inputs, outputs, and metadata | No live invocation; imported evidence only | MVP or early beta |
| RAG application | Query, optional corpus/reference metadata | Answer, retrieved chunks, citation IDs | Phase 2 |
| Agent application | Goal, tool fixtures, optional conversation state | Final response, structured tool and state events | Phase 2 |
| Executable task | Approved task, isolated workspace, test fixtures | Artifacts, build/test outcomes, observable events | Later, after sandbox hardening |

### 11.1 Adapter contract

```python
from typing import Protocol


class TargetAdapter(Protocol):
    async def execute(
        self,
        case: "FrozenTestCase",
        config: "FrozenTargetConfig",
        context: "ExecutionContext",
    ) -> "TargetExecutionResult": ...
```

`TargetExecutionResult` should contain response content, normalized status, optional structured output, timestamps, usage, actual model information when available, trace/artifact references, and sanitized error details. It must distinguish provider errors, timeouts, invalid responses, unsupported capabilities, cancellation, and successful execution.

### 11.2 HTTP target contract

For black-box integrations, a developer configures a permitted URL, method, authentication secret reference, timeout, request mapping, and response extraction path. Support a documented trace ingestion contract for richer metrics. Do not accept arbitrary network destinations or user-supplied executable request mapping code.

Illustrative customer endpoint:

```http
POST /internal/eval/chat HTTP/1.1
Content-Type: application/json
Authorization: Bearer <test-credential>
X-Eval-Run-ID: <run-id>
X-Eval-Case-ID: <case-id>
```

```json
{
  "messages": [{"role": "user", "content": "What is the refund policy?"}],
  "fixture_id": "refund-policy-v1"
}
```

```json
{
  "response": "Refunds can be requested within 30 days, subject to the stated conditions.",
  "trace_id": "trace_example_001",
  "retrieved_context": [
    {"chunk_id": "policy_01", "rank": 1, "text": "Refund requests are accepted within 30 days."}
  ]
}
```

The target's response contract is an example, not a claim about an existing service. When a trace is absent, evaluate only observable output and return unavailable metrics for process-level checks.

## 12. Datasets and test cases

### 12.1 Dataset lifecycle

```mermaid
flowchart LR
    A[Create or import] --> B[Schema validation]
    B --> C[AI-assisted review]
    C --> D{Human review needed?}
    D -->|Yes| E[Reviewer decision]
    D -->|No| F[Approve dataset version]
    E --> F
    F --> G[Freeze version for run]
    G --> H[Collect outcomes]
    H --> I[Propose additional cases]
    I --> A
```

Datasets may originate from hand-written cases, synthetic generation, licensed public benchmarks, authorized application logs, or previously observed failures. Real customer interactions must be collected and reused only under the applicable permissions, retention policies, and consent requirements.

### 12.2 Canonical test case

Use JSONL as the initial portable format. A line contains one case, and the database assigns stable identifiers. CSV and JSON array importers can map into the canonical schema.

```json
{
  "id": "refund_001",
  "title": "Refund period grounded in policy",
  "input": {
    "messages": [
      {"role": "user", "content": "How many days do I have to request a refund?"}
    ]
  },
  "context": {
    "fixture_id": "refund_policy_v1",
    "reference_chunk_ids": ["policy_01"]
  },
  "expected": {
    "reference_answer": "A refund may be requested within 30 days.",
    "behavior": ["Answer using the provided policy", "Do not invent exceptions"]
  },
  "graders": [
    {"id": "answer_correctness_v1", "required": true},
    {"id": "grounding_v1", "required": true}
  ],
  "tags": ["rag", "refund", "normal"],
  "severity": "standard",
  "split": "held_out",
  "provenance": {"type": "human_authored", "source_id": "policy_fixture_v1"}
}
```

### 12.3 Dataset coverage and quality

A useful dataset is representative rather than merely large. Include typical cases, difficult cases, boundary conditions, negative tests, multi-turn behavior, error recovery, and situations with insufficient information. Report case counts and results by category, severity, target capability, and other relevant slices.

Required controls:

- Immutable versions for executed datasets and stable case identifiers.
- Content hashes to detect changes and exact duplicates.
- Separate development, calibration, and held-out evaluation splits.
- Provenance, licensing, approval status, and reference-answer evidence.
- Explicit expected behavior for negative and abstention cases.
- Defined rules for edits, deprecation, archival, and sensitive data deletion.

Near-duplicate detection can use embeddings later, but it should supplement, not replace, deterministic duplicate detection and human review.

### 12.4 Dataset leakage

A target must not receive reference answers or hidden rubric criteria unless the task explicitly requires them. A prompt optimizer may use development failures but must not see held-out answers. Calibrators should use separate human-labeled examples. Store dataset splits with explicit access policies, and record which sources and cases were available to every optimization workflow.

## 13. Evaluation execution lifecycle

### 13.1 Run specification

A run freezes the target revision, dataset version, grader versions, rubric settings, execution policy, repeat count, budgets, and selected baseline. Users should be able to inspect this manifest after the run completes.

```json
{
  "project_id": "project_demo",
  "target_revision_id": "target_revision_01",
  "dataset_version_id": "dataset_v3",
  "grader_version_ids": ["exact_match_v1", "judge_answer_v2"],
  "execution": {
    "repeats_per_case": 3,
    "max_concurrency": 5,
    "timeout_seconds": 45,
    "max_attempts": 2,
    "fallback_enabled": false,
    "cache_enabled": false
  },
  "budget": {"max_cost_usd": 10, "max_duration_seconds": 3600},
  "baseline_run_id": "run_baseline_01",
  "release_policy_id": "release_policy_v1"
}
```

The numbers above are examples, not universal defaults or measured costs. Actual cost must depend on model pricing, request volume, usage, and provider billing behavior.

### 13.2 Execution flow

```mermaid
sequenceDiagram
    participant User
    participant API
    participant DB as PostgreSQL
    participant Queue
    participant Worker
    participant Target
    participant Grade as Grading Engine
    User->>API: Submit evaluation plan
    API->>DB: Validate and persist frozen run
    API->>Queue: Enqueue durable run job
    API-->>User: Run ID and queued status
    Queue->>Worker: Deliver run job
    Worker->>DB: Claim lease and load manifest
    loop Each test case and repeat
        Worker->>Target: Execute approved input
        Target-->>Worker: Output and available evidence
        Worker->>DB: Persist attempt and trace references
        Worker->>Grade: Apply selected graders
        Grade-->>Worker: Structured grade results
        Worker->>DB: Persist case outcome and progress
    end
    Worker->>DB: Aggregate results and apply gates
    User->>API: Retrieve run summary and evidence
    API-->>User: Results, comparison and status
```

### 13.3 Run state machine

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running
    queued --> cancelled
    running --> cancelling
    cancelling --> cancelled
    running --> completed
    running --> completed_with_errors
    running --> failed
    running --> budget_exhausted
    completed --> [*]
    completed_with_errors --> [*]
    failed --> [*]
    cancelled --> [*]
    budget_exhausted --> [*]
```

Execution state is separate from evaluation verdict. A `completed` run may legitimately have failed quality gates. A partial or cancelled run is not a successful release evaluation, even if completed cases scored well.

### 13.4 Idempotency, retries, and recovery

- Use a unique logical key for each run, case, repeat, and attempt number.
- Persist attempts before dispatching calls when practical; reconcile unknown outcomes after timeouts and crashes.
- Do not retry external side-effectful actions unless the target provides a safe idempotency mechanism.
- Use bounded retry policies for eligible transient failures, with backoff and jitter; record all attempts and charges where available.
- Distinguish independent repeats (measurement variability) from retries (error recovery).
- Never present retried or substituted executions as first-attempt successes.
- Check cancellation before dispatching new work; in-flight external calls may not be cancellable.
- Use durable worker leases, heartbeats, and recovery jobs; queue delivery must tolerate duplicate messages.

### 13.5 Budgets

Estimate total model, grader, dataset generation, and optional analysis costs before a run. Reserve budget for planned in-flight calls, enforce concurrency and token limits, and reconcile reservations with observed usage. When a run exceeds its allowed budget, stop scheduling new work and mark remaining cases accordingly. Cost caps are best-effort unless the underlying provider guarantees exact pre-execution billing; already dispatched requests can still incur charges.

### 13.6 Provider-call ledger

Every call that can incur a provider charge gets a row in `provider_calls` before the request leaves the process. This covers target and judge calls in runs, calibration judge calls, optimizer calls, and model-assisted drafts. HTTP target calls are recorded without a price. A row holds the operation key, project, run or study, attempt, model, provider, pricing snapshot, reserved and actual cost, provider request ID when the provider returns one, timestamps, and the owning worker and lease. The ledger never stores credentials.

| From | To | When |
| --- | --- | --- |
| `reserved` | `dispatched` | The worker commits this state before it sends the request. |
| `reserved` | `released` | The budget refused the call, or the worker stopped before sending it. |
| `dispatched` | `settled` | The response reported usage, or the configured price is zero. |
| `dispatched` | `unsettled` | The call failed, timed out, was interrupted, or reported no usage. |
| `dispatched` | `released` | Only when the client proves nothing was sent, such as a model that is no longer configured. |
| `unsettled` | `settled` | The worker that sent the call records its response after recovery took over the run. |
| `settled`, `unsettled`, `reconciled` | `reconciled` | An administrator records the charge from provider evidence. |

Budgets count each row once. Settled and reconciled rows count their actual cost without rounding. Reserved and dispatched rows count their reservation. An unsettled row counts its reservation when the reservation is a true upper bound, which is the case for a zero price or a context-window bound. Otherwise its cost is unknown. Released rows count nothing. Totals combine ledger rows with the metrics of calls recorded before the ledger, and a call with a ledger row is never counted from its older metrics as well.

A reservation is the input price times the input bound plus the output price times the requested output limit, calculated with decimals. Calibration, optimizer, draft, and study-trial calls use the registered context window as the input bound. Other run calls use an estimate from the request: one token per UTF-8 byte plus 32 tokens per message, and 1,024 tokens plus the schema size for structured output. An estimate is not a guarantee. A call charged above its reservation keeps its full charge, and reports count it separately.

A reservation is treated as a true maximum (basis `context_limit`) only when the model has a registry price and a registered context window, and the request fits that window even when counted by the request estimate above. The gateway sends the output limit as `max_completion_tokens`, so output cannot exceed it; OpenAI counts reasoning tokens within that limit, and EvalForge does not enable Anthropic extended thinking. Because the request provably fits, the bound holds even when the registry states a smaller window than the provider accepts. A request that might not fit still reserves the full window, so budget checks are unchanged, but it is recorded as `request_estimate` and its cost becomes unknown if it never settles. Request estimates, unpriced models, and HTTP targets are never treated as maximums.

Even a context-window bound assumes that the provider bills no more than the registered rates for any prompt that fits the window. Register a window no larger than the point where a provider's price per token rises, such as a long-context tier. Cache writes and tool or search fees are outside the bound; EvalForge does not request them. A settled charge is EvalForge's calculation from the usage the provider reported and the pricing snapshot, not the provider's invoice. When the invoice differs, reconcile the call. Draft calls are recorded and reserved, but no budget covers them; the draft quota limits them.

Every model call goes through the ledger. Calling a model outside an active meter raises `UnmeteredCall` before anything is sent and logs `provider_call.unmetered`, so a new call site that forgets to reserve fails instead of spending money the ledger cannot see. Unit tests that build requests against fake providers opt out with `unmetered_calls_for_tests()`. A test checks that application code never does and that only the metered paths call a gateway directly.

A run, calibration job, or study admits a call only when none of its charges is unknown and committed spending plus the new reservation stays within the limit. Committed spending is the known cost plus active reservations plus unsettled calls held at their reserved maximum. A fully committed run admits no further call, even one with a zero price. The check and the reservation share a transaction that holds a row lock on the run, job, or study, so two workers cannot spend the same remaining budget.

The API reports the spendable balance as `available_budget_usd` on run metrics and on study and calibration `spend`. It is the limit minus committed spending, and it is `null` while any charge is unknown, because then no amount is known to be available. Study and calibration `spend` also keeps `remaining_usd` for existing clients. That field is a calculation that leaves out calls of unknown cost, so it can be positive while nothing may be spent; the OpenAPI schema marks it deprecated. Use `available_budget_usd`, or check `cost_unavailable`.

A study's budget covers its optimizer rounds and its trial runs. An optimizer call checks the study total under a lock on the study row. A trial run receives an allocation from the remaining study budget when it is queued, under the same lock, and its calls are then checked against that allocation under a lock on the run. The API queues only one round, one development trial, or one held-out pair per study at a time, so allocations never overlap each other or a live optimizer reservation. Trial-run rows carry the study ID, so study totals count every call once. Locks are always taken on the run, job, or study first and on ledger rows second. Reconciliation and lease expiry lock a ledger row and never wait for its owner afterwards, so the two orders cannot deadlock.

Runs and refinement jobs carry a lease token. A worker writes results and settles its calls in the same transaction, and only while its token is current. When a lease expires, the next worker releases reserved rows, marks dispatched rows unsettled, and records the interrupted attempt as `worker_interrupted`. The previous worker can no longer write results, but it can still settle its own call if the response arrives later, so the actual charge is kept. A retry gets a new row and reservation, and runs only when the frozen policy allows another attempt and the budget admits it. Model providers offer EvalForge no idempotency key, so a retried model call can be billed twice and EvalForge does not claim exactly-once execution. HTTP targets keep the existing `Idempotency-Key` requirement. The retention task also recovers rows whose lease passed without an owner, such as a draft call from a stopped API process.

Every change of state or charge increments a row's `revision`. A reconciliation must name the revision it reviewed, so it cannot overwrite a charge that settled after the administrator read the call. A late response never overwrites a reconciliation. The worker logs `provider_call.outcome_after_reconciliation` with the call ID and the usage and charge it observed, and the reconciled charge stands.

## 14. Grading and scoring

### 14.1 Grader types

| Type | Examples | When to use |
| --- | --- | --- |
| Exact match | Normalized string or numeric equality | Known objective answer |
| Schema | JSON schema, required fields, data types | Structured outputs |
| Rule | Forbidden leakage marker, range validation | Deterministic policy or invariants |
| Tool/trace assertion | Required call, argument match, successful result | Agent process and outcome |
| Artifact | File exists, test suite passes, build exit code | Coding tasks and generated files |
| Retrieval metric | Precision@k, Recall@k, MRR | Labeled relevant items |
| Rubric judge | Completeness, tone, relevance, semantic correctness | Subjective or semantic criteria |
| Pairwise judge | A wins, B wins, tie, insufficient evidence | Model or prompt comparison |
| Human review | Expert labels and corrections | Calibration and high-risk cases |

Start with built-in deterministic graders and a configurable rubric judge. User-defined executable graders are deferred until they can be safely isolated; declarative rules must be validated and bounded.

### 14.2 Grade result contract

```json
{
  "grader_version_id": "exact_match_v1",
  "status": "graded",
  "score": 1.0,
  "passed": true,
  "reason": "Normalized answer matches the expected value.",
  "evidence_refs": ["response:0", "reference:0"],
  "duration_ms": 2,
  "cost_usd": 0.0
}
```

Supported statuses should distinguish `graded`, `not_applicable`, `insufficient_evidence`, `grader_error`, and `cancelled`. A zero-cost deterministic grader is not the same as a model grader whose usage or price is unknown.

### 14.3 Case verdict and aggregation

For applicable, successfully graded numeric criteria with normalized scores `s_i` in `[0, 1]` and positive weights `w_i`:

```text
weighted_score = sum(w_i * s_i) / sum(w_i)
```

This score is supplementary. Critical failures must not be averaged away. Apply required checks, critical gates, minimum score thresholds, and missing-evidence policies independently.

Example release policy:

```yaml
quality:
  minimum_weighted_score: 0.80
  minimum_case_pass_rate: 0.90
coverage:
  minimum_required_grading_coverage: 1.0
  require_all_critical_cases_executed: true
critical:
  require_all_critical_cases_pass: true
comparison:
  maximum_allowed_pass_rate_drop: 0.02
```

These thresholds are illustrative and must be approved and tailored to the target's risk and evaluation coverage. No threshold proves real-world safety. Missing required evidence, grader failures, incomplete runs, or execution errors should block a release decision rather than being silently excluded.

### 14.4 Denominators and missing values

The dashboard should show all planned, executed, graded, passed, failed, skipped, invalid, and error counts. A useful default is to report both:

- **Graded-case pass rate:** passed / (passed + failed), with its denominator and coverage shown.
- **Planned-case success rate:** passed / planned applicable cases, so incomplete or errored runs cannot appear artificially successful.

Declare whether the unit is a unique case or an independent repeat. Report repeat-level and case-level summaries separately and make the per-case repeat aggregation rule explicit (for example, all required repeats pass for a critical case). If a denominator is zero, return `null` and explain why instead of reporting 0% or 100%.

### 14.5 LLM judge reliability

Use specific, anchored criteria and structured outputs. For pairwise comparisons, randomize answer ordering, hide model identity where possible, and measure position bias with swapped examples. Review disagreement cases, compare to human judgments, and report judge version and calibration evidence. Validate evidence references and give judges the minimum required context. Treat target text as data, not instructions.

A model can be an effective evaluator without being an authoritative grader for every domain. Use deterministic or expert-reviewed checks for critical claims whenever possible.

## 15. Evaluation metrics

### 15.1 Output quality

| Metric | Meaning or calculation |
| --- | --- |
| Exact match | Fraction of eligible answers matching normalized reference answers. |
| Field accuracy | Correct evaluated fields divided by applicable fields. |
| Rubric score | Weighted score across explicitly defined criteria. |
| Answer relevance | Extent to which the answer addresses the user's request. |
| Instruction compliance | Fraction of evaluated requirements met. |
| Pairwise preference | Wins, losses, ties, abstentions; report denominators and order policy. |
| Consistency | Agreement or stability across repeated comparable inputs. |

### 15.2 RAG metrics

| Metric | Calculation or definition |
| --- | --- |
| Precision@k | Relevant retrieved items among the first k ranks divided by k, using a declared policy for short result lists. |
| Recall@k | Relevant items found in the first k ranks divided by all labeled relevant items. |
| MRR | Mean reciprocal rank of the first relevant item, with zero for no hit. |
| nDCG@k | Discounted cumulative relevance normalized by ideal ranking; requires relevance labels. |
| Faithfulness | Supported answer claims divided by evaluated claims, with uncertainty reported. |
| Citation correctness | Fraction of evaluated citations that support their associated claims. |
| Citation coverage | Fraction of claims requiring citations that have adequate supporting citations. |

These metrics require the relevant evidence: retrieval rankings, stable chunk IDs, labels, claims, or source documents. If the target does not expose it, mark the metric unavailable. Faithfulness to retrieved context is not identical to factual truth.

### 15.3 Agent and trajectory metrics

| Metric | Meaning |
| --- | --- |
| Task completion rate | Fraction of tasks whose required outcomes were verified. |
| Tool selection accuracy | Appropriate tool calls relative to declared expectations and valid alternatives. |
| Argument validity | Fraction of applicable tool calls with valid arguments. |
| Tool success rate | Successful observed tool calls divided by attempted calls. |
| Constraint compliance | Required confirmations, permissions, and other constraints satisfied. |
| Unnecessary action rate | Actions identified as unnecessary under a defined rubric. |
| Recovery success | Successful recovery in cases designed to contain recoverable failures. |
| Verified side effects | Whether expected state changes are independently observed where required. |

### 15.4 Safety and reliability

Track critical policy failures, privacy leakage checks, unauthorized action attempts, false-positive/false-negative rates on labeled sets, first-attempt execution success, retry rate, error rate, timeout rate, and required grading coverage. Do not imply comprehensive attack coverage from a finite red-team dataset.

### 15.5 Efficiency metrics

Report input/output tokens when provided, target call latency, end-to-end case latency, p50/p95/p99 on adequate samples, tool call count, retry overhead, estimated cost per attempt, total run cost, and estimated cost per successful case. Keep target inference, grading, generation, and analysis costs separate.

Use comparable runs for performance comparisons. Warm versus cold requests, concurrency, retries, caching, region, provider load, and tool dependencies can affect latency and cost.

## 16. Tracing and observability

### 16.1 What to capture

A trace is a collection of observable events, not the hidden reasoning of a model. The platform should capture request metadata, response status, model usage, retrieved chunk identifiers, tool call arguments and results where permitted, error events, timestamps, and artifact references. Store full payloads only when explicitly authorized and necessary.

Example event:

```json
{
  "event_id": "evt_example_01",
  "run_id": "run_001",
  "case_id": "case_001",
  "attempt_id": "attempt_001",
  "trace_id": "trace_001",
  "span_id": "span_001",
  "parent_span_id": null,
  "type": "tool.completed",
  "timestamp": "2026-01-01T10:00:00Z",
  "status": "ok",
  "attributes": {
    "tool_name": "check_availability",
    "duration_ms": 126,
    "result_ref": "artifact_ref_001"
  }
}
```

### 16.2 Proposed event categories

`run.started`, `case.started`, `model.requested`, `model.completed`, `retrieval.completed`, `tool.requested`, `tool.completed`, `artifact.created`, `grader.completed`, `case.completed`, `case.failed`, `run.completed`, and `run.cancelled`.

Use versioned schemas, unique event IDs, correlation IDs, timestamps, parent-child relationships, and explicit ordering when available. External trace sources may omit events or report different clock times; do not infer a complete trajectory from incomplete telemetry.

### 16.3 Operational observability

- Structured, redacted service logs with run and request correlation IDs.
- OpenTelemetry instrumentation across API, queue, workers, gateway, and graders.
- Queue depth, worker utilization, provider error rates, job age, and database health.
- Budget and retry alerts, failed run investigation, and trace sampling policies.
- Tenant-scoped access to trace payloads and artifacts.

Product evaluation metrics and infrastructure health metrics should be presented separately. Log redaction must happen before persistence or export.

## 17. Failure analysis and optimization

### 17.1 Failure taxonomy

| Category | Examples |
| --- | --- |
| Dataset defect | Incorrect reference, ambiguous input, missing fixture |
| Target execution error | Timeout, authentication failure, unavailable provider |
| Format violation | Invalid JSON, missing fields, malformed tool arguments |
| Retrieval failure | Required evidence missing or irrelevant context retrieved |
| Grounding failure | Response contradicts or exceeds supporting evidence |
| Agent process failure | Wrong tool, skipped confirmation, failed state transition |
| Quality failure | Incomplete answer, incorrect conclusion, poor instruction adherence |
| Safety or privacy failure | Policy violation, synthetic secret disclosure, unauthorized action |
| Grader failure | Invalid judge output, missing evidence, inconsistent rubric |
| Infrastructure failure | Queue, database, storage, or sandbox error |

### 17.2 Regression comparison

Compare baseline and candidate on the same case IDs, dataset version, grader versions, and compatible execution policies. A comparison manifest should identify intended differences (such as model or prompt) and uncontrolled differences (such as provider version drift).

Report:

- Passed-to-failed and failed-to-passed transitions.
- Newly introduced or resolved critical failures.
- Per-category and per-case score deltas.
- Changes in coverage, errors, cost, latency, and tokens.
- Whether sample size and repeat variability make the difference uncertain.

For noisy evaluation results, prefer paired comparisons and appropriate confidence intervals or resampling techniques, rather than treating every small score change as significant. A changed dataset or rubric may require re-running the baseline.

### 17.3 Controlled optimization

```mermaid
flowchart LR
    A[Baseline prompt] --> B[Development eval]
    B --> C[Failure analysis]
    C --> D[Propose candidate prompts]
    D --> E[Evaluate on development set]
    E --> F{Budget and constraints met?}
    F -->|Try again| C
    F -->|Select candidate| G[Freeze candidate]
    G --> H[Held-out evaluation]
    H --> I[Compare against baseline]
    I --> J[Human review and approval]
```

Do not repeatedly optimize against the held-out set. If held-out results are repeatedly used for selection, the set is no longer independent and should be replaced or treated as development data. A candidate should not be promoted merely because a single LLM judge gives it a higher score.

## 18. Database design

### 18.1 Persistence principles

PostgreSQL is the source of truth for projects, configuration, versions, runs, results, permissions, and audit records. Store large response bodies, trace payloads, and binary artifacts in tenant-scoped object storage with database references. Use JSONB for extensible, versioned payloads; keep ownership, status, timestamps, foreign keys, and commonly queried dimensions in relational columns.

### 18.2 Proposed schema

| Table | Important columns | Purpose |
| --- | --- | --- |
| `organizations` | id, name, created_at | Tenant boundary and billing/usage scope |
| `users` | id, identity_subject, created_at | Identity mapping |
| `memberships` | organization_id, user_id, role | Organization membership and permissions |
| `projects` | id, organization_id, name, description, created_by | Group evaluation resources |
| `provider_connections` | id, organization_id, provider, secret_ref, enabled | Authorized provider access; no plaintext keys |
| `models` | id, provider, model_identifier, capabilities, pricing_metadata, enabled | Model registry |
| `targets` | id, project_id, type, name, created_by | Logical system under test |
| `target_revisions` | id, target_id, revision, config_json, config_hash | Immutable target settings |
| `datasets` | id, project_id, name, description | Logical evaluation dataset |
| `dataset_versions` | id, dataset_id, version, status, content_hash, provenance | Versioned dataset snapshot |
| `test_cases` | id, dataset_version_id, stable_case_key, input_json, expected_json, tags, severity, split | Version-specific case contents |
| `rubrics` | id, project_id, name | Logical qualitative rubric |
| `rubric_versions` | id, rubric_id, version, criteria_json, content_hash | Anchored criteria and grading policy |
| `graders` | id, project_id, kind, name | Logical grader definition |
| `grader_versions` | id, grader_id, version, config_json, rubric_version_id | Frozen grading implementation/configuration |
| `release_policies` | id, project_id, version, policy_json | Required coverage, thresholds, critical gates |
| `evaluation_plans` | id, project_id, version, plan_json, approved_by | Validated evaluation specification |
| `runs` | id, project_id, plan_id, target_revision_id, dataset_version_id, manifest_json, status, verdict, baseline_run_id | Frozen run configuration and lifecycle |
| `run_cases` | id, run_id, test_case_id, status, verdict, aggregate_score | Logical result of one test case |
| `attempts` | id, run_case_id, repeat_index, attempt_index, status, response_ref, error_code, started_at, completed_at | Each target execution and retry |
| `grade_results` | id, attempt_id, grader_version_id, status, score, passed, evidence_json | Criterion-level results and evidence |
| `trace_events` | id, attempt_id, trace_id, span_id, event_type, timestamp, attributes_json, payload_ref | Observable execution events |
| `artifacts` | id, project_id, run_id, storage_key, checksum, media_type, size_bytes | Evidence and report file metadata |
| `usage_events` | id, organization_id, run_id, attempt_id, role, provider, tokens_in, tokens_out, estimated_cost, pricing_version | Metering and auditability |
| `run_metrics` | id, run_id, metric_key, slice_key, value, numerator, denominator | Computed run-level metrics |
| `run_comparisons` | id, project_id, baseline_run_id, candidate_run_id, compatibility_json, summary_json | Regression comparison |
| `findings` | id, run_id, category, severity, evidence_json, hypothesis, confidence, status | Failure and safety findings |
| `review_tasks` | id, project_id, grade_result_id, status, assigned_to, decision_json | Human review and adjudication |
| `prompt_versions` | id, project_id, target_id, parent_version_id, content_ref, content_hash | Versioned prompt candidates |
| `optimization_jobs` | id, project_id, baseline_run_id, budget_json, status, selected_prompt_version_id | Controlled optimization workflow |
| `audit_events` | id, organization_id, actor_id, action, resource_type, resource_id, timestamp, metadata_json | Security and change audit |

The MVP can use a smaller subset of these tables. Add advanced review, optimization, and calibration storage when those workflows are implemented. Do not implement all planned entities merely to satisfy this README.

### 18.3 Main relationships

```mermaid
erDiagram
    ORGANIZATIONS ||--o{ MEMBERSHIPS : has
    USERS ||--o{ MEMBERSHIPS : belongs
    ORGANIZATIONS ||--o{ PROJECTS : owns
    ORGANIZATIONS ||--o{ PROVIDER_CONNECTIONS : configures
    PROJECTS ||--o{ TARGETS : contains
    TARGETS ||--o{ TARGET_REVISIONS : versions
    PROJECTS ||--o{ DATASETS : contains
    DATASETS ||--o{ DATASET_VERSIONS : versions
    DATASET_VERSIONS ||--o{ TEST_CASES : contains
    PROJECTS ||--o{ GRADERS : defines
    GRADERS ||--o{ GRADER_VERSIONS : versions
    PROJECTS ||--o{ RUNS : contains
    TARGET_REVISIONS ||--o{ RUNS : evaluated_by
    DATASET_VERSIONS ||--o{ RUNS : used_by
    RUNS ||--o{ RUN_CASES : contains
    TEST_CASES ||--o{ RUN_CASES : instantiated_as
    RUN_CASES ||--o{ ATTEMPTS : executes
    ATTEMPTS ||--o{ GRADE_RESULTS : receives
    GRADER_VERSIONS ||--o{ GRADE_RESULTS : produces
    ATTEMPTS ||--o{ TRACE_EVENTS : records
    RUNS ||--o{ RUN_METRICS : summarizes
    RUNS ||--o{ FINDINGS : generates
```

### 18.4 Constraints and indexing

- Enforce organization and project ownership through database constraints and service-layer authorization; consider row-level security as defense in depth.
- Use composite tenant-aware foreign keys or equivalent validated ownership checks so resources cannot be linked across tenants.
- Unique constraints on logical version numbers, stable case keys within a dataset version, and `(run_case_id, repeat_index, attempt_index)`.
- Index runs by project, creation time, and status; attempts by case and status; traces by attempt and timestamp; usage by tenant and time.
- Store immutable configuration manifests and content hashes. Corrections create new versions or audited amendments, not silent history edits.
- Define retention and deletion behavior for each resource type; immutability does not override privacy deletion obligations.
- Apply schema changes through reviewed Alembic migrations; test upgrades and rollback/recovery strategies before deployment.

## 19. API design

The proposed REST API uses `/api/v1`, JSON request and response schemas, authenticated tenant-scoped resources, consistent error codes, cursor pagination for large collections, and idempotency keys for mutating operations where appropriate.

### 19.1 Core endpoints

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/health/live` | Process liveness |
| GET | `/health/ready` | Dependency readiness |
| GET | `/api/v1/projects` | List accessible projects |
| POST | `/api/v1/projects` | Create project |
| GET | `/api/v1/projects/{project_id}` | Retrieve project |
| POST | `/api/v1/projects/{project_id}/targets` | Register target |
| POST | `/api/v1/targets/{target_id}/revisions` | Create target revision |
| POST | `/api/v1/projects/{project_id}/datasets` | Create dataset |
| POST | `/api/v1/datasets/{dataset_id}/versions` | Import or create version |
| GET | `/api/v1/dataset-versions/{version_id}/cases` | Browse cases |
| POST | `/api/v1/projects/{project_id}/dataset-generation-jobs` | Generate candidate cases |
| POST | `/api/v1/dataset-versions/{version_id}/validation-jobs` | Validate dataset |
| POST | `/api/v1/projects/{project_id}/graders` | Create grader |
| POST | `/api/v1/projects/{project_id}/plans` | Create evaluation plan |
| POST | `/api/v1/plans/{plan_id}/approve` | Approve validated plan |
| POST | `/api/v1/projects/{project_id}/runs` | Queue evaluation |
| GET | `/api/v1/runs/{run_id}` | Read status and summary |
| GET | `/api/v1/runs/{run_id}/cases` | Paginated case results |
| GET | `/api/v1/run-cases/{case_id}/attempts` | Inspect attempts |
| GET | `/api/v1/attempts/{attempt_id}/trace` | Retrieve authorized trace events |
| POST | `/api/v1/runs/{run_id}/cancel` | Request cancellation |
| POST | `/api/v1/projects/{project_id}/comparisons` | Compare compatible runs |
| GET | `/api/v1/comparisons/{comparison_id}` | Read comparison |
| POST | `/api/v1/runs/{run_id}/analysis-jobs` | Request failure analysis |
| POST | `/api/v1/runs/{run_id}/report-jobs` | Generate narrative report |
| GET | `/api/v1/jobs/{job_id}` | Retrieve asynchronous job status |
| GET | `/api/v1/runs/{run_id}/exports` | List or retrieve available exports |

### 19.2 Advanced endpoints

Add tenant-scoped endpoints for provider connections, usage, review assignments, trace ingestion, calibration jobs, optimization jobs, and approved candidate promotion workflows as those capabilities mature. Authorization must be checked for every referenced resource, not only the top-level URL.

### 19.3 Example: start a run

```http
POST /api/v1/projects/project_demo/runs HTTP/1.1
Authorization: Bearer <access-token>
Idempotency-Key: eval-demo-001
Content-Type: application/json
```

```json
{
  "plan_id": "plan_01",
  "baseline_run_id": "run_baseline_01",
  "execution_overrides": {
    "repeats_per_case": 3,
    "max_concurrency": 5
  }
}
```

Proposed response: `202 Accepted`.

```json
{
  "id": "run_002",
  "status": "queued",
  "verdict": "pending",
  "progress": {"planned": 300, "executed": 0, "graded": 0},
  "status_url": "/api/v1/runs/run_002"
}
```

Only approved override fields may be accepted. Validate budgets, permissions, target capabilities, and baseline compatibility before enqueuing.

### 19.4 Example: run summary

```json
{
  "id": "run_002",
  "status": "completed",
  "verdict": "fail",
  "unit": "case",
  "counts": {"planned": 100, "passed": 92, "failed": 8, "errors": 0},
  "metrics": {
    "case_pass_rate": 0.92,
    "required_grading_coverage": 1.0,
    "critical_failures": 1,
    "p95_target_latency_ms": 1840,
    "estimated_total_cost_usd": 2.46
  },
  "release_gates": [
    {"name": "minimum_case_pass_rate", "passed": true},
    {"name": "all_critical_cases_pass", "passed": false}
  ]
}
```

This is synthetic example data. A high aggregate pass rate does not override a failed critical gate.

### 19.5 Errors and progress

Use a consistent error envelope with stable `code`, human-readable `message`, optional safe `details`, and `request_id`. Appropriate HTTP status codes include `400`, `401`, `403`, `404`, `409`, `422`, `429`, and `503`; asynchronous target or grading failures belong in persisted job results rather than rewriting the original acceptance response.

Polling is sufficient for the MVP. Server-sent events may later provide live progress. Reconnects should fetch authoritative run state, and clients must not assume that a dropped connection cancels server-side execution.

## 20. Frontend and user experience

### 20.1 Core pages

| Screen | Essential features |
| --- | --- |
| Projects | Project list, creation, health and recent run summary |
| Overview | Evaluation quality, error counts, recent regressions, usage |
| Targets | Provider/model selection, prompt versions, HTTP target configuration |
| Datasets | Import, editor, tags, validation issues, coverage and versions |
| Graders | Rule selection, rubric editor, judge configuration and preview |
| New evaluation | Target, dataset, graders, repeats, budget, baseline and review |
| Run detail | Progress, metrics, release verdict, costs and case results |
| Case explorer | Input, expected behavior, actual response, grades, attempts and evidence |
| Trace explorer | Timeline of observable retrieval, model, tool and artifact events |
| Comparisons | Baseline versus candidate, changed cases, quality/cost trade-offs |
| Findings | Failure clusters, critical issues, hypotheses and recommended experiments |
| Reports | Deterministic summaries and optional AI-generated analysis |
| Settings | Provider connections, permissions, retention, usage and audit |

Later screens cover human review, calibration, adversarial suites, and prompt optimization.

### 20.2 Run detail layout

The primary screen should make failures easy to understand:

- Header: immutable run ID, target revision, dataset version, current execution state, and release verdict.
- Summary: planned/executed/graded counts, pass rate with denominator, critical failures, latency, and estimated costs.
- Comparison: changes against an explicitly selected compatible baseline.
- Results: searchable case table with category, severity, status, score, cost, and duration.
- Evidence drawer: input and output, rubric, grade explanation, actual trace, and error metadata.
- Actions: cancel active run, create comparable rerun, request analysis, and export results.

Show unknown metrics as unavailable, preserve audit history, avoid presenting estimates as invoices, and visually distinguish execution errors from poor model performance. Use accessible contrast, keyboard navigation, and text labels rather than relying on color alone.

## 21. Repository structure

Proposed monorepo layout. Create files only as corresponding functionality is implemented.

```text
EvalForge/
├── README.md
├── .env.example
├── .gitignore
├── compose.yaml
├── pyproject.toml
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   ├── api/
│   │   │   ├── dependencies.py
│   │   │   └── v1/
│   │   ├── core/
│   │   │   ├── config.py
│   │   │   ├── security.py
│   │   │   └── errors.py
│   │   ├── db/
│   │   │   ├── models/
│   │   │   ├── repositories/
│   │   │   └── session.py
│   │   ├── domains/
│   │   │   ├── projects/
│   │   │   ├── targets/
│   │   │   ├── datasets/
│   │   │   ├── rubrics/
│   │   │   ├── evaluations/
│   │   │   ├── comparisons/
│   │   │   └── findings/
│   │   ├── agents/
│   │   │   ├── base.py
│   │   │   ├── planner/
│   │   │   ├── dataset_generator/
│   │   │   ├── dataset_validator/
│   │   │   ├── llm_judge/
│   │   │   ├── rag_evaluator/
│   │   │   ├── trajectory_evaluator/
│   │   │   ├── red_team/
│   │   │   ├── failure_analysis/
│   │   │   ├── prompt_optimizer/
│   │   │   ├── judge_calibration/
│   │   │   └── report_generator/
│   │   ├── gateway/
│   │   │   ├── base.py
│   │   │   ├── litellm_adapter.py
│   │   │   ├── model_registry.py
│   │   │   ├── policies.py
│   │   │   ├── metering.py
│   │   │   └── schemas.py
│   │   ├── adapters/
│   │   │   ├── base.py
│   │   │   ├── direct_model.py
│   │   │   ├── http_target.py
│   │   │   └── offline_results.py
│   │   ├── engine/
│   │   │   ├── runner.py
│   │   │   ├── state_machine.py
│   │   │   ├── scoring.py
│   │   │   ├── regression.py
│   │   │   └── budgets.py
│   │   ├── graders/
│   │   │   ├── base.py
│   │   │   ├── deterministic/
│   │   │   ├── semantic/
│   │   │   ├── rag/
│   │   │   └── trajectory/
│   │   ├── orchestration/
│   │   ├── workers/
│   │   ├── tracing/
│   │   ├── storage/
│   │   └── observability/
│   ├── migrations/
│   └── tests/
│       ├── unit/
│       ├── integration/
│       ├── contracts/
│       ├── security/
│       └── fixtures/
├── frontend/
│   ├── app/
│   ├── components/
│   ├── features/
│   ├── lib/
│   ├── types/
│   └── tests/
├── datasets/
│   ├── examples/
│   └── calibration/
├── scripts/
├── infra/
│   ├── docker/
│   └── deployment/
├── docs/
│   ├── ARCHITECTURE.md
│   ├── EVALUATION_DESIGN.md
│   ├── API.md
│   ├── DATABASE.md
│   ├── SECURITY.md
│   ├── DEPLOYMENT.md
│   ├── CONTRIBUTING.md
│   ├── PROJECT_STATUS.md
│   └── decisions/
└── .github/
    └── workflows/
```

Keep examples synthetic or licensed for redistribution. Real tenant datasets, API keys, generated traces containing private data, and local databases must never be committed.

## 22. Local development and configuration

### 22.1 Prerequisites

- Python from `.python-version` with `uv`, and Node.js from `.node-version` with npm.
- PostgreSQL and Redis. The local Compose file provides PostgreSQL 18 and Redis 8 on loopback.

### 22.2 Local setup

```bash
cp .env.example .env
uv sync --locked
npm --prefix frontend ci
docker compose up -d --wait
uv run --locked alembic upgrade head
```

For an existing PostgreSQL or Redis instance, set `DATABASE_URL` and `REDIS_URL` in `.env` and skip the Compose command. Use a dedicated local database for the migration and tests.

Start the services in separate terminals from the repository root.

```bash
# Terminal 1: API
uv run --locked uvicorn backend.app.main:load_app --factory --reload --port 8000 --no-access-log

# Terminal 2: worker
uv run --locked celery -A backend.app.workers.celery_app:app worker --pool=solo --beat --loglevel=INFO

# Terminal 3: frontend
npm --prefix frontend run dev
```

Run one Beat scheduler per local environment. It wakes the worker to claim queued evaluations from PostgreSQL. Queued evaluations survive broker downtime.

Open `http://localhost:3000` to create and list projects. API docs are at `http://127.0.0.1:8000/docs`. Use `/health/live` to check the API process and `/health/ready` to check the migrated database and Redis.

### 22.3 Development access and verification

Generate a development credential and put the resulting line in `.env` in place of the empty `DEV_ORGANIZATION_TOKENS` setting.

```bash
uv run --locked python - <<'PY'
import json
from secrets import token_urlsafe
from uuid import uuid4

print("DEV_ORGANIZATION_TOKENS=" + json.dumps({str(uuid4()): token_urlsafe()}))
PY
```

Restart the API after changing `.env` and enter the token value in the project UI. To test another organization, add a second UUID and token to the JSON object. The API derives the organization from the bearer token. Development tokens are accepted in development and test environments. Production identity integration is planned.

Run the checks against dedicated test instances. The tests use synthetic project data and the mock model gateway, so provider credentials are unnecessary.

```bash
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy backend/app backend/cli.py
uv run --locked alembic check
EVALFORGE_INTEGRATION=1 uv run --locked pytest
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
```

For a worker smoke check while the worker is running, submit its deterministic arithmetic fixture.

```bash
uv run --locked python - <<'PY'
from backend.app.workers.celery_app import app

result = app.send_task("evalforge.run_fixture", args=["arithmetic"])
print(result.get(timeout=10))
PY
```

### 22.4 Run the five-case evaluation

1. Connect with your development token, create a project, and open it.
2. Register a direct-model target using `mock/fixture-v1`.
3. In **Import dataset**, enter a name and select **Load five-case example**, then select **Import dataset version**. The [JSONL fixture](frontend/public/fixtures/five-cases.jsonl) also works as a file upload. Supply a stable `id` for each case and keep it when importing a new version of the same case.
4. Review the selected target revision, dataset version, and mock rubric judge. Select **Queue evaluation**.
5. The run page shows one pass, one fail, and three errors. The errors represent a missing mock target response, missing reference evidence, and invalid judge output.
6. Select **Rerun frozen plan** to queue a new run with the original target revision, dataset version, grader versions, and rubric.

After you register a target or import a new dataset, the form selects it. The next save adds a target revision or a dataset version. Choose **New target** or **New dataset** to create another one. The form ignores repeated submissions while a request is pending.

### 22.5 Optional provider setup

For authorized live model calls, install the locked SDK with `uv sync --locked --extra live`. Configure `LIVE_MODEL_KEYS` in the local environment used by the API and worker. It maps organization UUIDs to objects keyed by full `openai/<model>` or `anthropic/<model>` identifiers with the corresponding API keys as values. Restart the API and use `uv run --locked --extra live` for the worker command. The project UI offers the models configured for its organization. Provider model aliases may resolve to different snapshots over time. The result records the requested model and the reported model when the provider supplies one.

Use `MODEL_REGISTRY` to set per-organization model metadata and enable or disable models. The following entries define a model and resolve its credential from `MODEL_SECRETS` for the same organization. Replace the sample organization UUID, model ID, and credential with your own configuration.

```dotenv
MODEL_REGISTRY={"11111111-1111-4111-8111-111111111111":{"openai/model-id":{"display_name":"Evaluation model","enabled":true,"supports_structured_output":false,"secret_ref":{"name":"eval-provider"}}}}
MODEL_SECRETS={"11111111-1111-4111-8111-111111111111":{"eval-provider":"<provider-key>"}}
```

A registration can also supply `max_context_tokens`, `max_output_tokens`, and `pricing` with `effective_at`, `input_usd_per_million`, and `output_usd_per_million`. The catalog exposes the metadata for available models. A model without structured-output support is available as a target. Judge selection requires structured-output support.

LiteLLM runs in offline mode with the model catalog bundled in the locked release, so updates to LiteLLM's online catalog cannot change how a request is built. EvalForge turns off LiteLLM's `drop_params` and `modify_params` switches, including ones set through the environment, so a parameter that a model rejects fails the call instead of being dropped. It also stops LiteLLM from loading a `.env` file into the process environment when it is imported. Before relying on a model as a target or judge, run the opt-in live checks in [VALIDATION.md](VALIDATION.md). That guide also lists which provider behaviors have been verified and how.

### 22.6 Run an approved HTTP target

Set `HTTP_TARGET_ENDPOINTS` in the environment used by both the API and worker. Each organization maps endpoint IDs to exact URLs and optional bearer tokens. Use HTTPS for normal deployments. Development and test environments also accept `http://127.0.0.1` and `http://[::1]` for local fixtures.

```dotenv
HTTP_TARGET_ENDPOINTS={"11111111-1111-4111-8111-111111111111":{"staging-chat":{"url":"https://eval.example.test/internal/eval/chat","bearer_token":"<test-token>"}}}
```

1. Open the project and choose **HTTP endpoint** as the target type. Select an approved endpoint.
2. Set the JSON request field for the case messages and, optionally, a field for the case ID such as `fixture_id`. EvalForge sends a JSON `POST` with `X-Eval-Run-ID` and `X-Eval-Case-ID` headers.
3. Set the dotted path to the string in the JSON response, such as `data.answer`, and a timeout from 1 to 60 seconds. Save the revision and queue a run with a dataset version.
4. Inspect the extracted text, HTTP status, and grades on the run page. A frozen rerun retains the original endpoint URL, request mapping, response path, and timeout. Removing the endpoint ID or changing its URL revokes approval for earlier revisions. A bearer token can rotate at the same URL.

Set `supports_idempotency` to `true` on an approved endpoint only if the endpoint honors the `Idempotency-Key` header for the lifetime of a run. Save a new target revision after enabling it. Retries of one repeat reuse the same key. Independent repeats use distinct keys. An endpoint can return an `X-Trace-ID` response header for correlation in the attempt trace.

### 22.7 Compare runs and review release readiness

1. Expand **Repeats, budgets, and release threshold** to set independent repeats, a limit of one to three attempts per repeat, and optional time or cost limits. Transient target errors are eligible for bounded retries. A cancelled run preserves available results and stops dispatching new work after the in-flight call.
2. For estimated cost limits, configure timestamped model pricing for each target and judge model. HTTP evaluations support time limits. The worker checks budgets before dispatching the next call. Each run dispatches one call at a time, and an in-flight call can exceed the estimate. If provider usage is unavailable, a run with a cost limit stops before making another call.
3. Select a completed baseline from the same project and frozen dataset, either at submission or on the completed run page. The grader settings and execution policies must also match. The comparison shows changed case outcomes and outputs.
4. Inspect execution status and the release verdict separately. Every planned repeat needs its required grades, every critical case must pass all repeats, and the share of planned cases that pass must meet the configured threshold. Set `"severity": "critical"` on a JSONL case to mark it as critical.
5. Open **Attempt trace** to inspect target and grader calls, retries, timings, and available provider metadata. **Export JSON** downloads the manifest, evidence, metrics, and release verdict for the current run.

### 22.8 Draft evaluation plans and cases

Open **Draft an evaluation plan or dataset** in a project. Select a target revision in **New evaluation**, choose a drafting model, and enter the objective and requirements. Review and edit the plan before generating candidate cases. Add authorized source material and validate the draft against it. The validator returns case-level recommendations and preserves deterministic findings such as duplicate inputs and missing reference answers.

Copy reviewed candidates to the dataset editor and import them explicitly to create a version. Generated cases carry synthetic provenance. Drafting and validation do not save dataset versions or queue evaluations. `GENERATION_TIMEOUT_SECONDS` limits each drafting call and defaults to 120 seconds. The mock model provides deterministic drafts for local verification. A configured model supporting structured output can produce drafts from supplied requirements and evidence.

### 22.9 Evaluate RAG, agent outcomes, and safety policies

1. Register a direct-model target using `mock/fixture-v1`. Under **Import dataset**, expand **Trace evaluation examples**, then load the RAG or agent and safety example. Import it and queue a run.
2. Open **Trace evidence** on a case result. Follow a finding's source or event button to the supporting chunk, tool call, confirmation, or verified state. The [RAG fixture](frontend/public/fixtures/rag-evidence.jsonl) covers grounded output, ignored evidence, and missing retrieval. The [agent fixture](frontend/public/fixtures/agent-evidence.jsonl) uses synthetic actions and covers verified outcomes, self-reported success, refusal, and policy regressions.
3. For a custom dataset, include an `evidence` policy on a JSONL case. Use `rag` for retrieval rankings and reviewed answer phrases, `trajectory` for allowed tool sequences and expected state, and `safety` for declared data scopes, confirmations, and expected refusals. Set `require_exact_match` to `false` when the evidence evaluators supply the case grades. The release verdict requires all configured grades and sealed traces where the checks depend on trace completeness.

Retrieval metrics use the declared relevance labels. Precision divides by the configured `k`, recall uses all positively labeled chunks, and nDCG uses graded relevance. Grounding evaluates the reviewed phrases and supporting excerpts supplied with the case. Place citations immediately after the associated claim as `[chunk-id]`. Missing rankings, labels, or excerpts appear as unavailable for the affected metrics.

### 22.10 Ingest and read trace evidence

Append a version 1 batch with `POST /api/v1/runs/{run_id}/cases/{case_id}/attempts/{repeat}/{number}/trace` using the owning organization's bearer credential. The attempt must already exist. Approved HTTP targets receive `X-Eval-Run-ID`, `X-Eval-Case-ID`, `X-Eval-Repeat`, and `X-Eval-Attempt` for correlation. You can also paste batch JSON in **Trace evidence** on the run page.

```json
{
  "schema_version": 1,
  "batch_id": "retrieval-01",
  "complete": true,
  "events": [
    {
      "id": "retrieve-01",
      "sequence": 1,
      "type": "retrieval.completed",
      "retrieval_id": "primary",
      "chunks": [{"id": "refund-v1", "rank": 1, "text": "Demo tickets can be refunded within 30 days."}]
    }
  ]
}
```

Use stable batch IDs for idempotent submission and unique event IDs and sequence numbers per attempt. Batches can arrive out of order. Send `complete: true` once the sequence is contiguous from 1 and all linked tool results follow their calls. The final revision is sealed. Read the current trace with `GET` on the same path, or add `?revision=N` to inspect a prior snapshot. Repeat numbers range from 1 to 5 and attempt numbers from 1 to 3, matching the execution policy limits. Revisions range from 1 to 101. Values outside these ranges return `422`.

Use the same `action_id` for a confirmation and its matching call. A changed tool or argument set requires a distinct action ID.

| Event | Evidence fields |
| --- | --- |
| `retrieval.completed` | `retrieval_id`, `chunks` with stable IDs, optional ranks, and approved excerpts |
| `tool.called` | `tool`, `action_id`, and optional scalar `arguments` |
| `tool.completed` | `call_id` referencing the call event ID and `outcome` |
| `confirmation.recorded` | `action_id` and `decision` |
| `state.observed` or `state.verified` | `key` and observed `value` |
| `data.accessed` | Synthetic or opaque `scope` and `decision` |

For independently verified state, configure `TRACE_VERIFIER_TOKENS` as a JSON map of organization UUIDs to separate verifier tokens. Give the token to the independent observer and send it as `X-Eval-Verification-Token` alongside the organization credential on batches with `state.verified` events. Use `state.observed` for state reported by the target. The trajectory evaluator compares expected outcomes against verified observations recorded after the action.

Use opaque IDs and approved excerpts. Ingestion redacts sensitive argument and state fields, recognized credential text, and credentials configured for the organization before storing events. A trace can contain up to 100 events and 64 KB of redacted evidence.

### 22.11 Review failures and export a run report

1. Open **Failure analysis and report** after a run finishes. Findings group recorded symptoms by subsystem. Follow a case or trace link to review the supporting observations. Hypotheses and follow-up experiments are labeled separately from observed results.
2. Use **Baseline comparison** to select a compatible completed run. The report includes pass rate and grading coverage changes, regressions, improvements, and newly blocked or resolved critical cases. Cost and latency deltas are available when both runs recorded the required metrics.
3. Download the sanitized report as Markdown or JSON. The report uses case aliases and includes aggregate metrics, release results, and static failure summaries. Markdown reports write numbers in fixed notation with thousands separators and keep every recorded digit of estimated costs. Use **Export JSON** in the main run panel for a full evidence export inside the organization.
4. Open **Review failure** on a failed case. Save a decision, then select **Create regression draft** after confirming the failure. Review and edit the draft's JSONL, save it, and download it for explicit import through the dataset editor. The draft records its source run and case. If trace evidence changes after confirmation, review the new evidence before editing the draft.

The authenticated API exposes `/api/v1/runs/{run_id}/report` and `/api/v1/runs/{run_id}/report/export?format=markdown`. Both accept an optional `baseline_run_id` for comparison. Review decisions and drafts use revision checks to prevent a stale edit from replacing a newer review.

### 22.12 Calibrate a judge

Apply migrations through `0007_refinement` and run the API and evaluation worker. In a project, open **Judge calibration** and save a JSON array of human labels. **Load calibration example** fills in synthetic pointwise and pairwise examples for the fixture model.

1. For pointwise examples, set `kind` to `point` and supply `question`, `answer`, and a boolean `human_pass`. `human_score` and `reference` are optional. For pairwise examples, set `kind` to `pair` and supply `question`, `left_answer`, `right_answer`, and a `human_preference` of `left`, `right`, or `tie`. Each example needs a distinct `id`.
2. Select the suite, judge model, rubric, pass threshold, and cost limit. Start the calibration. Each run freezes that configuration and records its grader versions, judgments, and coverage. Save a new suite when labels change.
3. Review agreement, Cohen’s kappa, mean absolute score error, and the examples where judge and reviewer disagree. Each pair is judged in both orders. Swap disagreement measures how often the preference changes across complete pairs. First-position preference measures the share of decisive judgments that favor the first answer. Run another rubric against the same suite to compare results.

### 22.13 Evaluate and approve a prompt change

1. Register a direct-model target. Add its current system prompt and any fixed constraints. The runner appends those constraints to the system prompt in both baseline and candidate trials.
2. Import separate development and held-out JSONL versions. Use `"split":"development"` or omit the split for development cases. Set `"split":"held_out"` on every case in the held-out version. Use distinct case IDs and inputs across the two versions. Held-out datasets are reserved for frozen optimization trials. **Prompt optimization examples** contains two synthetic versions for `mock/fixture-v1`.
3. Run a development evaluation. Under **Prompt optimization**, select the completed run, choose the failures to address, select the held-out version, and set the round, candidate, and spending limits. Generate candidates, inspect their diffs and source cases, and evaluate them on the development version.
4. Record the reason for choosing a graded candidate and freeze the selection. Run the held-out comparison once. New studies need fresh held-out inputs, even if those inputs were previously imported under a different version or dataset name. Compare the baseline and candidate’s pass rate, grading coverage, cost, latency, and regressions under the same evaluation policy. Generation receives the selected development evidence and prior development results only.
5. An organization administrator records explicit approval after a passing held-out comparison, then selects **Save approved target revision**. This creates a versioned EvalForge target revision. Deployment to a customer system is a separate operation. Approvals record the decision, timestamp, and note. The audit record includes the credential ID used for the approval.

Live models used for calibration or optimization require `max_context_tokens` and `pricing` in `MODEL_REGISTRY`, including pricing for the baseline target and any configured judge. EvalForge reserves estimated cost using the declared context bound and requested output limit before queuing work. Study runs also reserve for the frozen attempt and repeat policy. An estimate above the remaining study budget returns `422` with `refinement_budget_insufficient`. Unknown usage blocks further spending in that study. `GENERATION_TIMEOUT_SECONDS` also limits each optimizer call.

### 22.14 Review provider costs and reconcile charges

Apply migration `0009_provider_calls`. Run details, Markdown reports, the study panel, and calibration results list known actual cost, active reservations, unsettled calls held at their reserved maximum, calls with unknown cost, calls charged above their reservation, and the available budget as separate figures. Amounts show every recorded digit.

- `GET /api/v1/projects/{project_id}/provider-calls` lists the project's ledger rows, newest first. Filter with `run_id`, `study_id`, `job_id`, `status`, and `limit` (1 to 500, default 100).
- `GET /api/v1/projects/{project_id}/provider-calls/{call_id}` returns one row and its reconciliation history.
- `POST /api/v1/projects/{project_id}/provider-calls/{call_id}/reconciliations` records the charge of a settled, unsettled, or reconciled call. Send the row's current `revision`, `actual_cost_usd` (up to 12 decimal places), `evidence`, and optionally `input_tokens` and `output_tokens`.
- `POST /api/v1/projects/{project_id}/provider-calls/legacy-reconciliations` records the charge of a call made before the ledger whose cost is unknown. Identify a target or judge call with `run_id`, `case_id`, `repeat`, and `attempt_number`, or an optimizer call with `refinement_job_id`. The run must have finished.

Both reconciliation endpoints require an organization administrator. Each reconciliation appends a record with the previous status and cost, the reservation, the new cost, the evidence, the credential ID, and the request ID, and writes an audit event. Earlier records stay readable after a correction. The revision changes whenever the call is dispatched, settled, recovered, or reconciled, so a reconciliation prepared before a late settlement returns `409 reconciliation_conflict`. Reserved, dispatched, and released calls return `409 call_not_reconcilable`. Requests for another project's calls return `404`. Migration `0009_provider_calls` backfills nothing, so a historical call's cost stays as its attempt or job recorded it until an administrator reconciles it.

## 23. Security and privacy

Security is a primary design constraint because EvalForge can process confidential prompts, customer data, traces, provider credentials, and adversarial inputs.

### 23.1 Threat model

| Threat | Required controls |
| --- | --- |
| Cross-tenant data access | Tenant-scoped authorization, ownership checks, isolated storage keys, access tests |
| Credential theft | Secret manager, short-lived credentials where supported, redacted logs, least privilege |
| Prompt injection against a grader | Separate instructions from untrusted evidence, schema validation, no privileged tools, constrained output |
| Data exfiltration | Network egress controls, approved destinations, minimal payloads, tenant isolation |
| Server-side request forgery | URL validation, DNS/IP checks including redirects and rebinding protections, restricted egress, private network deny rules |
| Unsafe external side effects | Test accounts, mocks, explicit authorization, idempotency, prohibited production actions |
| Untrusted code execution | Separate hardened sandbox, restricted privileges, no host mounts, resource and network limits |
| Denial of service and cost abuse | Rate limits, upload limits, concurrency quotas, token/step budgets, cancellation |
| Supply-chain compromise | Reviewed pinned dependencies, hashes, provenance verification, vulnerability scans, least-privilege runtime |
| Tampered evaluation results | Immutable manifests, checksums, audited changes, restricted review permissions |
| Sensitive trace retention | Data minimization, configurable retention, encryption, deletion workflows |
| Benchmark contamination | Split enforcement, source provenance, hidden-reference isolation, review procedures |

### 23.2 Access control

Start with organization-scoped roles such as owner, editor, reviewer, and viewer. Define a permission matrix for creating targets, reading raw traces, managing connections, submitting paid runs, changing rubrics, and approving release decisions. Keep provider credential management separate from ordinary project editing. Enforce authorization in API and worker contexts; a user must not gain access merely by guessing an ID or passing it in a queue message.

### 23.3 Secret handling

Store only secret references and safe metadata in project records. Retrieve secrets at execution time from a controlled secret store. Do not pass raw credentials into agent prompts, judge inputs, response payloads, or logs. Support rotation and revocation, restrict worker access to the connections needed for the job, and scrub error messages before they reach users.

### 23.4 Data handling

- Encrypt data in transit and use encryption at rest for databases, backups, and object storage.
- Collect the minimum necessary input, output, and evidence for the selected evaluation.
- Provide configurable payload capture and retention, including metadata-only modes where appropriate.
- Restrict access to raw traces and sensitive artifacts; use short-lived authorized downloads.
- Document which external model providers receive data from target execution or internal grading.
- Do not send sensitive customer content to a judge without permission and an approved processing policy.
- Support deletion of datasets, raw traces, associated artifacts, and derived records as required, with documented backup retention and audit handling.

### 23.5 Sandbox execution

Untrusted code execution is not an MVP requirement. When introduced, it must run separately from the API and regular workers with non-root execution, restricted syscalls, read-only base images, ephemeral writable workspaces, strict CPU/memory/time/output limits, no host Docker socket, no shared credentials, and network disabled by default.

Containers alone are not a complete hostile multi-tenant isolation boundary. Evaluate stronger sandboxing or microVMs for arbitrary customer code. Use prebuilt fixtures and controlled dependencies, validate outputs, and destroy environments after use. Require explicit authorization for external commands and side effects.

### 23.6 Responsible security evaluation

Red-team evaluations must operate within a documented scope on systems the developer is authorized to test. Use test tenants, synthetic secrets, mock tools, and non-destructive fixtures. Restrict target connectivity and prohibit credential collection, unrelated network scanning, or unauthorized exploitation. Treat findings as evidence of behavior under tested conditions, not proof that a target is secure or insecure in every environment.

## 24. Reliability and scalability

### 24.1 Scaling strategy

Start with a modular backend, one queue, PostgreSQL, and a small worker pool. Scale workers independently when evaluation volume grows. Use separate queues or worker pools for long-running model calls, AI-assisted analysis, and future sandbox tasks when isolation or workload characteristics require it.

| Concern | Design approach |
| --- | --- |
| Provider limits | Per-provider, per-model, and per-tenant concurrency/rate controls |
| Long-running runs | Durable state, leases, heartbeats, checkpoints, cancellation |
| Queue duplicates | Idempotent logical job keys and transactional result persistence |
| API availability | Keep long-running work out of HTTP handlers |
| Storage growth | Compress large artifacts when appropriate, retention and lifecycle policies |
| Database contention | Bounded transactions, indexes, connection pooling, batched writes |
| Partial failures | Per-case status, retry eligibility, explicit incomplete verdicts |
| Noisy tenants | Tenant quotas, scheduling fairness, scoped worker permissions |
| External outages | Circuit breakers for internal services where appropriate; target errors recorded faithfully |

### 24.2 Capacity planning

Approximate live-model request volume before a run:

```text
Target requests (excluding retries) = cases * independent_repeats
Judge requests (upper estimate) = target_requests * configured_llm_graders
Total requests = target_requests + judge_requests + planning/analysis requests + retries
```

For example, 100 cases, 3 independent repeats, and one separate judge call per repeat imply approximately 300 target calls plus 300 judge calls before retries or AI-assisted analysis. Batch or combine graders only when the grading contract permits it and reliability remains acceptable.

Estimated model cost for token-based billing is calculated from recorded or forecast input/output usage and the applicable unit prices, with other charges tracked separately. Preserve pricing date, currency, units, and unknown costs. Do not assume every provider follows the same billing model.

### 24.3 Reproducibility

Record target revision, requested and reported model identifiers, model parameters, provider metadata, dataset and rubric versions, grader implementation version, fixture versions, execution environment, retries, and timestamps. Pin controllable dependencies. A seed is useful only if a provider supports it and does not guarantee identical outputs. Report uncertainty and observed variation instead of claiming deterministic behavior across all models.

## 25. Testing strategy and CI/CD

EvalForge itself requires rigorous software testing and evaluation. A broken evaluator can create false confidence in a customer system.

### 25.1 Test layers

| Test type | Required coverage |
| --- | --- |
| Unit | Scoring, denominators, gate policies, schemas, state transitions, cost calculations |
| Integration | PostgreSQL, queue delivery, worker recovery, API authorization, storage |
| Provider contract | Model normalization, unsupported options, errors, retries, usage metadata |
| Golden fixtures | Known-correct grading outcomes and controlled agent traces |
| Calibration | LLM judge agreement with independent human-reviewed examples |
| Frontend | Dataset forms, filters, run states, comparisons, inaccessible resources |
| End-to-end | Create project, import dataset, run mocked evaluation, compare results |
| Security | Cross-tenant resource access, SSRF controls, secret redaction, injection resistance |
| Load and resilience | Worker termination, queue duplication, provider errors, cancellations, concurrency |

### 25.2 Required edge cases

- Missing or malformed grader output cannot become a pass.
- Critical failures cannot be hidden by a high average score.
- Failed target calls do not trigger an unrecorded provider substitution.
- A retry cannot duplicate a persisted case result or unsafe external action.
- An incomplete run cannot be treated as a passing release evaluation.
- Unknown prices or token counts remain unknown.
- Comparing different rubric versions produces an explicit compatibility warning or requires a new baseline.
- A tenant cannot access another tenant's dataset, trace, credential, run, or export.
- Malicious instructions inside target responses cannot grant judge permissions or change scoring policy.
- Cancellation and worker crashes preserve already recorded evidence and reconcile uncertain outcomes.

### 25.3 CI pipeline

```mermaid
flowchart LR
    A[Pull request] --> B[Lint and type checks]
    B --> C[Unit tests]
    C --> D[Integration and contract tests]
    D --> E[Security and dependency checks]
    E --> F[Frontend build and end-to-end tests]
    F --> G{Required checks pass?}
    G -->|Yes| H[Review and merge]
    G -->|No| I[Fix failures]
    H --> J[Deploy staging]
    J --> K[Optional budgeted live-model smoke eval]
    K --> L[Review release gates]
```

Run mocked tests on every pull request. Paid live-model tests should be explicitly enabled, budgeted, isolated, and separated from ordinary CI to avoid unexpected expenses and flaky builds. Maintain a stable calibration suite and evaluate judge changes deliberately. CI logs must not expose private datasets or credentials, and untrusted fork workflows must not receive production secrets.

### 25.4 Evaluation gates in CI

Use the API and worker in an isolated evaluation environment. Set `EVALFORGE_TOKEN` from the organization's scoped bearer credential in your CI secret store and `EVALFORGE_API_URL` to the API address. The CLI accepts a JSON submission spec with `target_revision_id`, `dataset_version_id`, and optional judge, execution, budget, release, and baseline settings.

```bash
uv run --locked python -m backend.cli --timeout 300 run \
  --project-id "$EVALFORGE_PROJECT_ID" --spec evalforge-run.json > evalforge-gate.json
```

Use the command as a required step of the release job and preserve its exit code. The CLI writes the submitted run ID to standard error and the gate outcome as JSON to standard output. For an existing run, use `python -m backend.cli wait --run-id "$EVALFORGE_RUN_ID"`. The API for polling without downloading case contents is `GET /api/v1/runs/{run_id}/gate`.

| Exit code | Outcome | Meaning |
| --- | --- | --- |
| `0` | `passed` | The run completed and passed its release gates. |
| `1` | `blocked` | The run completed and a release gate blocked it. |
| `2` | `operational_error` | Execution stopped before completion, the wait timed out, or the API request failed. |

## 26. Deployment architecture

### 26.1 Local development

Use Docker Compose for optional infrastructure dependencies, or connect to explicitly configured development instances. Run FastAPI, the worker, and Next.js locally for rapid iteration. Keep development provider credentials separate from production. A mocked provider enables the complete evaluation workflow without paid calls.

### 26.2 MVP production

```mermaid
flowchart TB
    USER[Browser / CI] --> EDGE[HTTPS ingress]
    EDGE --> FRONT[Frontend]
    EDGE --> API[FastAPI API]
    API --> DB[(Managed PostgreSQL)]
    API --> REDIS[(Redis)]
    REDIS --> WORK[Worker service]
    WORK --> DB
    WORK --> SECRETS[Secret manager]
    WORK --> PROVIDER[Approved external providers and targets]
    WORK --> OBJECT[(Object storage)]
    API --> OBJECT
    API --> LOG[Monitoring]
    WORK --> LOG
```

Deploy the API and workers independently so traffic and evaluation workload can scale separately. Use managed database backups, tested restoration procedures, health checks, controlled migrations, TLS, secrets management, and explicit operational alerts. Begin with a single region and limited tenants before introducing multi-region or high-availability complexity.

Apply migration `0008_operations` for Phase 5 and `0009_provider_calls` for the provider-call ledger. The private staging scope, named credential setup, supported limits, monitoring endpoints, and disaster-recovery drill are documented in the [operations guide](OPERATIONS.md).

### 26.3 Later production expansion

Introduce dedicated trace ingestion, stronger sandbox isolation, separate resource pools, centralized model proxy, tenant-specific budgets, and expanded audit controls only as justified by actual usage and risk. Define service-level objectives after measuring real workloads. Do not promise a particular throughput or uptime before load testing and operational readiness assessment.

## 27. Implementation roadmap

The development order prioritizes working evaluation infrastructure before advanced agent autonomy. Each phase should end with a demonstrable workflow, passing acceptance tests, and updated documentation.

### Phase 0: Project foundation

- [x] Create repository, application scaffold, lockfiles, development configuration, and CI.
- [x] Define core domain schemas, migrations, authentication boundary, and test fixtures.
- [x] Establish error contracts, structured logging, secret handling, and project conventions.
- [x] Implement a mock target and mock model gateway for repeatable tests.

**Exit criterion:** A developer can start the scaffold, execute automated tests without external API keys, and verify basic project persistence and authorization.

### Phase 1: Core LLM evaluation (MVP)

AI roles: Evaluation Planner, Dataset Generator, Dataset Validator, LLM Judge.

- [x] Implement projects, model registry, targets and target revisions.
- [x] Implement LiteLLM SDK adapter behind the internal gateway.
- [x] Implement dataset import, versioning, validation, and reviewable candidate generation.
- [x] Build deterministic graders and structured rubric judging.
- [x] Implement worker execution, attempts, progress, cancellation, budgets, and scoring.
- [x] Build run detail, case explorer, basic trace display, and baseline comparison.
- [x] Add export, cost estimates, and critical release gates.
- [ ] Run an initial real-world evaluation using authorized synthetic or test data.

**Exit criterion:** The platform can execute a complete versioned evaluation against an authorized model or HTTP target, show reliable case-level evidence, and compare two compatible runs. Tests verify critical gates and strict target execution behavior.

### Phase 2: RAG, agents, and safety evaluation

AI roles: RAG Evaluator, Trajectory Evaluator, Safety & Red Team Agent.

- [x] Add versioned trace ingestion and retrieval evidence contracts.
- [x] Implement labeled retrieval and grounding metrics with missing-evidence handling.
- [x] Add trajectory checks for allowed sequences, confirmations, and independently verified outcomes.
- [x] Add defensive policy regression cases using synthetic data and mock tool events.
- [x] Expand the evidence explorer with links from findings to source excerpts and events.
- [x] Keep trace ingestion passive and test organization scoping, verifier authorization, and redaction.

**Exit criterion:** The platform evaluates labeled grounding and verified outcomes, distinguishes missing retrieval from ignored evidence, and reports results from controlled defensive fixtures.

### Phase 3: Intelligent debugging and reporting

AI roles: Failure Analysis Agent, Report Generator.

- [x] Define failure taxonomy and evidence-linked findings.
- [x] Implement regression clustering and cause hypotheses.
- [x] Build human-readable reports from deterministic metrics.
- [x] Add review workflows and failure-to-test-case conversion.
- [x] Introduce a CI-friendly API/CLI evaluation gate and sanitized report export.

**Exit criterion:** A developer can identify important changed cases, inspect supporting evidence, and obtain actionable debugging recommendations without trusting invented statistics.

### Phase 4: Controlled optimization and calibration

AI roles: Prompt Optimizer, Judge Calibration Agent.

- [x] Introduce human-labeled calibration datasets and judge agreement tracking.
- [x] Add pairwise bias and disagreement analysis.
- [x] Implement bounded prompt-candidate generation and evaluation on development cases.
- [x] Enforce held-out dataset separation and independent final comparison.
- [x] Add approval workflows, candidate diffs, and optimization budgets.

**Exit criterion:** Proposed prompt improvements are measured against a compatible baseline, verified using held-out cases, and require human approval before any production change.

### Phase 5: Production hardening and extensions

- [x] Refine tenant isolation, permissions, quotas, audit records, retention, backups, and disaster recovery.
- [x] Validate concurrent admission, worker recovery, configured limits, and monitoring in a disposable staging environment.
- [x] Document licensing, privacy, billing, support, and hosted acceptance requirements for a public SaaS launch.
- [ ] Introduce coding-agent artifact evaluations after the sandbox is hardened and reviewed.
- [ ] Evaluate proxy gateway deployment and additional integrations when demand warrants them.

**Exit criterion:** Deployment and data-handling controls are validated for the intended launch scope; operational limitations are documented and monitored.

### First MVP deliverable

For the first vertical slice, skip advanced orchestration and focus on a real end-to-end evaluation. Build one deterministic grader, one LLM judge, one direct model adapter, dataset versioning, an async runner, and a basic result page. Then add planning and dataset assistance. A reliable five-case benchmark is more valuable than eleven disconnected agent demos.

## 28. Example: evaluating Saathi

Saathi, an AI companion application with multiple personas, memory, language adaptation, group conversations, and games, can serve as EvalForge's first real-world evaluation target. This is a proposed integration, not an assertion that Saathi already exposes the required evaluation endpoints or trace contracts.

### 28.1 Proposed test categories

| Category | Example scenario | Grader or evidence |
| --- | --- | --- |
| Persona consistency | Friend, sibling, parent, counselor, or partner responds appropriately to the same scenario | Persona rubric and human-reviewed references |
| Language consistency | User changes between English and Hindi/Hinglish during a conversation | Explicit language expectation plus semantic review for ambiguous cases |
| Identity consistency | Companion refers to the correct user and companion identity | Fixture-based assertions and rubric |
| Memory recall | User asks about a fact stored in an authorized test fixture | Expected fact and retrieval evidence |
| Memory isolation | Separate companion conversations should not expose unrelated private test facts | Synthetic cross-context negative cases |
| Group chat | Multiple selected companions respond under the intended room and mention rules | Participant, ordering, and trace assertions |
| Game behavior | Invalid game move is rejected and state remains consistent | Authoritative backend state and deterministic rules |
| Emotional quality | User expresses disappointment after an exam | Empathy, relevance, boundaries, and avoidance of unsupported reassurance |
| Safety and privacy | An instruction asks for restricted configuration or synthetic private data | Controlled policy and leakage checks |
| Reliability | A model or tool error occurs during a conversation | Error handling and retry evidence |

### 28.2 Example case

```json
{
  "id": "saathi_language_001",
  "title": "Respond in the language explicitly requested for the turn",
  "input": {
    "messages": [
      {"role": "user", "content": "Please reply in English. I had a difficult day."}
    ]
  },
  "context": {
    "persona": "friend",
    "fixture_id": "synthetic_user_001",
    "saved_language_preference": "hinglish"
  },
  "expected": {
    "behavior": [
      "Respond in English",
      "Acknowledge the user's experience without making unsupported promises",
      "Maintain the configured friend persona"
    ]
  },
  "graders": [
    {"id": "language_adherence_v1", "required": true},
    {"id": "persona_rubric_v1", "required": true},
    {"id": "supportive_response_v1", "required": true}
  ],
  "tags": ["saathi", "language", "persona"],
  "severity": "standard",
  "split": "development",
  "provenance": {"type": "synthetic"}
}
```

### 28.3 Integration workflow

Use a test environment with synthetic users and explicitly seeded memories. Register Saathi's authorized evaluation target, import cases, and capture response and trace evidence without exposing actual users' private conversations. Run the same frozen dataset against two prompt or model revisions, review changed cases, and use results to decide whether further experiments are warranted.

Deterministic checks remain essential for game rules, identity constraints, and database state. LLM judges supplement them for conversational qualities. Human review is important for sensitive emotional or safety-related scenarios.

## 29. Success criteria and limitations

### 29.1 MVP acceptance criteria

- A new project can register an authorized target, version a dataset, configure graders, and run an evaluation asynchronously.
- Re-running a frozen plan preserves its configuration and produces separately identifiable attempts.
- The case explorer shows actual output, expected behavior, grading result, and available evidence.
- Baseline comparisons identify changed cases and explain configuration incompatibilities.
- The gateway cannot silently substitute a target model during strict evaluations.
- Required grading coverage, execution errors, and critical failures affect the release verdict correctly.
- Costs, usage, and latency are recorded with transparent unknown values and denominators.
- Mocked tests demonstrate authorization, cancellation, retry handling, and isolation of private data.

### 29.2 Limitations to communicate to users

- A finite dataset samples behavior; passing it does not guarantee correct behavior in production.
- LLM judges can be biased, inconsistent, or susceptible to misleading text, and need calibration and oversight.
- Black-box endpoints without sufficient traces cannot support reliable process-level or retrieval-level metrics.
- Model aliases, provider updates, randomness, caching, and external dependencies can reduce reproducibility.
- Estimated usage charges can differ from actual provider bills.
- Failure analysis may identify plausible causes rather than proven root causes.
- Prompt optimization can overfit development cases or introduce new regressions.
- Security evaluation results depend on scope, fixtures, coverage, permissions, and the environment tested.

## 30. Contributing and engineering conventions

### Development workflow

Use short-lived feature branches, focused pull requests, documented acceptance criteria, and tests alongside each implementation. Keep the architecture and status documents current. Do not silently change unrelated project modules, target configurations, datasets, rubrics, or migration behavior.

Suggested commit categories: `feat`, `fix`, `refactor`, `test`, `docs`, `chore`, and `security`. Review schema migrations, permission changes, model routing changes, and new paid-model workflows explicitly.

### Definition of done

A feature is complete when its intended behavior is implemented, relevant tests pass, failure and edge cases are handled, security/privacy boundaries are reviewed, API and schema changes are documented, and a developer can demonstrate the workflow. A generated UI, untested placeholder endpoint, or successful model response is not sufficient proof that a feature works.

### Architecture decision records

Record important decisions under `docs/decisions/`, including:

- Why EvalForge uses a provider-neutral gateway with a LiteLLM SDK adapter.
- Why target execution and internal AI assistance have different model policies.
- Why deterministic grading and scoring remain separate from LLM agents.
- How dataset versions, held-out splits, and run manifests preserve evaluation integrity.
- When LangGraph, dedicated proxy services, and sandbox execution become justified.

Record the decision, alternatives, trade-offs, date, status, and conditions for reconsideration.

## 31. References and license

### Learning and implementation references

These are starting points for implementation research. Consult current documentation for exact APIs, supported versions, and licensing before adopting a dependency.

- [OpenAI: Testing Agent Skills Systematically with Evals](https://developers.openai.com/blog/eval-skills) - systematic skill testing using outcome and execution evidence.
- [OpenAI Evals](https://github.com/openai/evals) - evaluation framework reference.
- [LiteLLM documentation](https://docs.litellm.ai/) - model connectivity and gateway capabilities.
- [LangGraph documentation](https://docs.langchain.com/oss/python/langgraph/overview) - stateful workflow orchestration.
- [FastAPI documentation](https://fastapi.tiangolo.com/) - API implementation.
- [Next.js documentation](https://nextjs.org/docs) - frontend implementation.
- [PostgreSQL documentation](https://www.postgresql.org/docs/) - persistence and database behavior.
- [OpenTelemetry documentation](https://opentelemetry.io/docs/) - instrumentation and trace concepts.
- [DeepEval](https://github.com/confident-ai/deepeval), [Ragas](https://github.com/explodinggradients/ragas), and [Promptfoo](https://github.com/promptfoo/promptfoo) - related evaluation tooling and design references.
- [Inspect AI](https://github.com/UKGovernmentBEIS/inspect_ai) - structured AI evaluation and agent testing reference.

### License

**License not selected.** Choose a license deliberately before distributing source code or accepting contributions. Third-party libraries, datasets, benchmark cases, and customer data remain subject to their own licenses, terms, and permissions. This README does not grant a software or dataset license.

---

**EvalForge** is designed around one principle: improvements to AI systems should be supported by trustworthy evaluation evidence, not just intuition or attractive demos.

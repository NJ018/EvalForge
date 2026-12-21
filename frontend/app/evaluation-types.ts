export type HttpTargetOptions = {
  endpoint_id: string;
  messages_field: string;
  case_id_field: string | null;
  response_path: string;
  timeout_seconds: number;
};

export type Target = {
  target_id: string;
  revision_id: string;
  name: string;
  version: number;
  model_id: string | null;
  http?: HttpTargetOptions & { url: string; supports_idempotency: boolean };
  system_prompt?: string;
  constraints?: string[];
};

export type Dataset = {
  dataset_id: string;
  version_id: string;
  name: string;
  version: number;
  case_count: number;
  splits?: ("development" | "calibration" | "held_out")[];
};

type EvaluationError = { code: string; message: string };

export type RunStatus = "queued" | "running" | "cancelling" | "cancelled" | "completed" | "failed" | "budget_exhausted";
export type CaseStatus = "pending" | "running" | "pass" | "fail" | "error" | "skipped";

export function isRunPending(status: RunStatus) {
  return status === "queued" || status === "running" || status === "cancelling";
}

export type Run = {
  id: string;
  project_id: string;
  status: RunStatus;
  manifest: {
    target: Target;
    dataset: Dataset;
    deterministic_grader: string;
    judge_grader: string | null;
    judge: { model_id: string; rubric: string; pass_threshold: number } | null;
    execution: {
      timeout_seconds: number;
      max_attempts: number;
      repeats_per_case: number;
      fallback_enabled: boolean;
      cache_enabled: boolean;
    };
    budget: { max_duration_seconds: number | null; max_cost_usd: string | null };
    release: { minimum_pass_rate: number };
    baseline_run_id: string | null;
    prompt_trial?: { study_id: string; stage: "development" | "held_out"; candidate_id: string | null; system_prompt: string | null };
  };
  rerun_of_id: string | null;
  created_at: string;
  error: EvaluationError | null;
};

export type Catalog = {
  models: { id: string; display_name: string | null; supports_structured_output: boolean }[];
  http_endpoint_ids: string[];
  targets: Target[];
  datasets: Dataset[];
  runs: Run[];
};

export type DatasetCase = {
  id: string;
  title: string;
  input: { messages: { role: string; content: string }[] };
  expected: { reference_answer: string | null; behavior: string[] };
  severity: "standard" | "critical";
  tags: string[];
  split: "development" | "calibration" | "held_out";
  evidence?: { require_exact_match: boolean };
};

export type EvidenceRef = { event_id: string; chunk_id: string | null };
export type EvidenceStatus = "pass" | "fail" | "insufficient_evidence";
export type EvidenceGrade = {
  evaluator_id: "rag.v1" | "trajectory.v1" | "safety.v1";
  status: EvidenceStatus;
  findings: { code: string; status: EvidenceStatus; message: string; references: EvidenceRef[] }[];
  metrics: {
    k: number;
    precision: number | null;
    recall: number | null;
    mrr: number | null;
    ndcg: number | null;
    faithfulness: number | null;
    citation_correctness: number | null;
    citation_coverage: number | null;
  } | null;
};

export type AttemptEvidence = {
  repeat: number;
  number: number;
  trace_revision: number | null;
  complete: boolean;
  grades: EvidenceGrade[];
};

type Scalar = string | number | boolean | null;
export type TraceEvent = { id: string; sequence: number; occurred_at: string | null } & (
  | { type: "retrieval.completed"; retrieval_id: string; chunks: { id: string; rank: number | null; text: string | null }[] }
  | { type: "tool.called"; tool: string; action_id: string; arguments: Record<string, Scalar> }
  | { type: "tool.completed"; call_id: string; outcome: "succeeded" | "failed" | "denied" }
  | { type: "state.observed" | "state.verified"; key: string; value: Scalar }
  | { type: "confirmation.recorded"; action_id: string; decision: "approved" | "denied" }
  | { type: "data.accessed"; scope: string; decision: "allowed" | "denied" }
);

export type Trace = { schema_version: number; revision: number; complete: boolean; events: TraceEvent[] };

export type CallMetrics = {
  latency_ms: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  estimated_cost_usd: string | null;
};

export type Grade = {
    grader_version_id: string;
    status: "graded" | "insufficient_evidence" | "grader_error";
    score: number | null;
    passed: boolean | null;
    reason: string;
    evidence: string | null;
    requested_model_id: string | null;
    reported_model_id: string | null;
    error: EvaluationError | null;
    metrics: CallMetrics | null;
};

export type Attempt = {
    number: number;
    repeat: number;
    status: "running" | "succeeded" | "error";
    requested_model_id: string | null;
    reported_model_id: string | null;
    http_status: number | null;
    trace_id: string | null;
    output: string | null;
    error: EvaluationError | null;
    started_at: string;
    finished_at: string | null;
    metrics: CallMetrics | null;
    judge_started_at: string | null;
    grades: Grade[] | null;
};

export type CaseResult = {
  case: DatasetCase;
  status: CaseStatus;
  grades: Grade[];
  attempt: Attempt | null;
  attempts: Attempt[];
  evidence: AttemptEvidence[];
};

export type RunDetail = Run & {
  cases: CaseResult[];
  result: {
    verdict: "pending" | "pass" | "blocked";
    reasons: string[];
    planned_repeats: number;
    fully_graded_repeats: number;
    planned_case_pass_rate: number;
    blocked_critical_case_ids: string[];
  };
  metrics: {
    duration_seconds: number | null;
    target_latency_ms_average: number | null;
    external_calls: number;
    input_tokens: number | null;
    output_tokens: number | null;
    estimated_cost_usd: string | null;
    known_cost_usd: string | null;
    unknown_cost_calls: number;
  };
};

export type RunComparison = {
  baseline_run_id: string;
  candidate_run_id: string;
  baseline_pass_rate: number;
  candidate_pass_rate: number;
  changed_cases: {
    case_id: string;
    title: string;
    baseline_status: CaseStatus;
    candidate_status: CaseStatus;
    baseline_outputs: (string | null)[];
    candidate_outputs: (string | null)[];
  }[];
};

export type RunReport = {
  run_id: string;
  status: RunStatus;
  cases: { total: number; passed: number; failed: number; errors: number; skipped: number; pending: number; running: number };
  release: RunDetail["result"];
  metrics: RunDetail["metrics"];
  findings: {
    code: string;
    category: string;
    observation: string;
    severity: "standard" | "critical";
    affected_case_ids: string[];
    hypothesis: string | null;
    confidence: "limited" | "moderate" | null;
    suggested_experiment: string | null;
    evidence: {
      case_id: string | null;
      repeat: number | null;
      attempt: number | null;
      check_id: string | null;
      trace_revision: number | null;
      event_id: string | null;
      chunk_id: string | null;
    }[];
  }[];
  comparison: {
    baseline_run_id: string;
    baseline_pass_rate: number;
    pass_rate_delta: number;
    grading_coverage_delta: number | null;
    cost_delta_usd: string | null;
    latency_delta_ms: number | null;
    input_tokens_delta: number | null;
    output_tokens_delta: number | null;
    changed_cases: { case_id: string; baseline_status: CaseStatus; candidate_status: CaseStatus }[];
    regressed_case_ids: string[];
    improved_case_ids: string[];
    new_critical_failure_ids: string[];
    resolved_critical_failure_ids: string[];
  } | null;
};

export type ReviewDecision = "needs_review" | "confirmed" | "dismissed";

export type CaseReview = {
  case_id: string;
  revision: number;
  decision: ReviewDecision;
  note: string;
  case_status: CaseStatus;
  regression_draft: (DatasetCase & { regression_source: { run_id: string; case_id: string } }) | null;
  updated_at: string;
};

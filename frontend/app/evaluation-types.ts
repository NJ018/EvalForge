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
};

export type Dataset = {
  dataset_id: string;
  version_id: string;
  name: string;
  version: number;
  case_count: number;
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
};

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

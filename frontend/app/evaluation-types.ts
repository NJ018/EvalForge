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
  http?: HttpTargetOptions & { url: string };
};

export type Dataset = {
  dataset_id: string;
  version_id: string;
  name: string;
  version: number;
  case_count: number;
};

type EvaluationError = { code: string; message: string };

export type Run = {
  id: string;
  project_id: string;
  status: "queued" | "running" | "completed" | "failed";
  manifest: {
    target: Target;
    dataset: Dataset;
    deterministic_grader: string;
    judge_grader: string | null;
    judge: { model_id: string; rubric: string; pass_threshold: number } | null;
    execution: {
      timeout_seconds: number;
      max_attempts: number;
      fallback_enabled: boolean;
      cache_enabled: boolean;
    };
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

export type CaseResult = {
  case: {
    id: string;
    title: string;
    input: { messages: { role: string; content: string }[] };
    expected: { reference_answer: string | null; behavior: string[] };
  };
  status: "pending" | "running" | "pass" | "fail" | "error";
  grades: {
    grader_version_id: string;
    status: "graded" | "insufficient_evidence" | "grader_error";
    score: number | null;
    passed: boolean | null;
    reason: string;
    evidence: string | null;
    requested_model_id: string | null;
    reported_model_id: string | null;
    error: EvaluationError | null;
  }[];
  attempt: {
    number: number;
    status: "running" | "succeeded" | "error";
    requested_model_id: string | null;
    reported_model_id: string | null;
    http_status: number | null;
    output: string | null;
    error: EvaluationError | null;
  } | null;
};

export type RunDetail = Run & { cases: CaseResult[] };

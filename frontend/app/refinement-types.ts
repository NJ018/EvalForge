import type { Spend } from "./costs";
import type { RunDetail, RunStatus } from "./evaluation-types";

export type JobStatus = "queued" | "running" | "completed" | "failed";
type ErrorInfo = { code: string; message: string };
type Preference = "left" | "right" | "tie";

export type CalibrationSuite = { id: string; name: string; examples: unknown[] };

export type Calibration = {
  id: string;
  status: JobStatus;
  created_at: string;
  judge: { model_id: string; rubric: string; pass_threshold: number };
  grader_version: string;
  pairwise_version: string;
  observations: {
    example_id: string;
    point_pass: boolean | null;
    point_score: number | null;
    point_reason: string | null;
    reported_model_id: string | null;
    orders: { first: "left" | "right"; preference: Preference | null; reason: string; reported_model_id: string | null }[];
  }[];
  agreement: {
    pointwise_planned: number;
    pointwise_graded: number;
    pointwise_agreement: number | null;
    cohen_kappa: number | null;
    scored_examples: number;
    mean_absolute_error: number | null;
    pairwise_planned: number;
    complete_pairs: number;
    compared_orders: number;
    pairwise_agreement: number | null;
    swap_disagreement: number | null;
    decisive_orders: number;
    first_position_preference: number | null;
    first_position_excess: number | null;
    disagreement_ids: string[];
    summary: string[];
  };
  error: ErrorInfo | null;
  max_cost_usd: string;
  spend: Spend | null;
};

export type RunScore = {
  id: string;
  status: RunStatus;
  verdict: "pending" | "pass" | "blocked";
  pass_rate: number;
  planned_repeats: number;
  fully_graded_repeats: number;
  metrics: RunDetail["metrics"];
};

export type StudySummary = {
  id: string;
  development_run_id: string;
  held_out_version_id: string;
  optimizer_model_id: string;
  created_at: string;
};

export type PromptCandidate = {
  id: string;
  generation_id: string;
  prompt: string;
  rationale: string;
  source_case_ids: string[];
  diff: string;
  development: RunScore | null;
};

export type TrialComparison = {
  baseline: RunScore;
  candidate: RunScore;
  regressions: string[];
  improvements: string[];
  changed_case_ids: string[];
};

export type Study = StudySummary & {
  baseline_prompt: string | null;
  constraints: string[];
  failure_case_ids: string[];
  max_rounds: number;
  max_candidates: number;
  max_cost_usd: string;
  spend: Spend;
  rounds: { id: string; status: JobStatus; error: ErrorInfo | null }[];
  candidates: PromptCandidate[];
  selection: { candidate_id: string; note: string; development: TrialComparison; selected_at: string } | null;
  approval: { candidate_id: string; note: string; approved_at: string } | null;
  held_out_baseline: RunScore | null;
  held_out_candidate: RunScore | null;
  held_out_comparison: TrialComparison | null;
  promoted_revision_id: string | null;
};

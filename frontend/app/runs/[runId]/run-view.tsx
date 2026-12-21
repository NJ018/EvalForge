"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { AccessForm, useAccess } from "../../access";
import { errorMessage, post, request, saveDownload } from "../../api";
import { isRunPending } from "../../evaluation-types";
import type { Attempt, CaseResult, Catalog, Run, RunComparison, RunDetail } from "../../evaluation-types";
import ReviewPanel from "./case-review";
import EvidenceExplorer, { traceAnchor } from "./evidence-explorer";
import ReportPanel from "./run-report";

function dollars(value: string | null | undefined) {
  return value == null ? "Unavailable" : `$${Number(value).toLocaleString(undefined, { maximumFractionDigits: 8 })}`;
}

function percent(value: number) {
  return `${(value * 100).toLocaleString(undefined, { maximumFractionDigits: 1 })}%`;
}

function AttemptTrace({ attempt }: { attempt: Attempt }) {
  return (
    <li>
      <strong>Repeat {attempt.repeat}, attempt {attempt.number}</strong> · {attempt.status}
      <p className="form-note">
        {new Date(attempt.started_at).toLocaleString()} · {attempt.metrics?.latency_ms == null ? "Latency unavailable" : `${attempt.metrics.latency_ms} ms`}
        {attempt.http_status != null && ` · HTTP ${attempt.http_status}`}
        {attempt.trace_id && <> · Trace <code>{attempt.trace_id}</code></>}
      </p>
      <p className="form-note">
        Input tokens {attempt.metrics?.input_tokens ?? "unavailable"} · Output tokens {attempt.metrics?.output_tokens ?? "unavailable"} · Estimated cost {dollars(attempt.metrics?.estimated_cost_usd)}
      </p>
      {attempt.reported_model_id && <p>Reported model {attempt.reported_model_id}</p>}
      {attempt.judge_started_at && <p className="form-note">Judge started {new Date(attempt.judge_started_at).toLocaleString()}</p>}
      {attempt.output != null && <pre>{attempt.output || "(empty output)"}</pre>}
      {attempt.error && <p>{attempt.error.message}</p>}
      {attempt.grades?.map((grade) => <p key={grade.grader_version_id}>
        <strong>{grade.grader_version_id}</strong> · {grade.score == null ? grade.status.replaceAll("_", " ") : percent(grade.score)} · {grade.reason}
        {grade.metrics && <> · {grade.metrics.latency_ms == null ? "Latency unavailable" : `${grade.metrics.latency_ms} ms`} · Estimated cost {dollars(grade.metrics.estimated_cost_usd)}</>}
      </p>)}
    </li>
  );
}

function CaseCard({ result, runId, token, terminal, onTraceChange }: {
  result: CaseResult; runId: string; token: string; terminal: boolean; onTraceChange: () => void;
}) {
  const { case: example, attempt, grades, status } = result;
  const casePath = `/runs/${runId}/cases/${encodeURIComponent(example.id)}`;
  return (
    <article className="panel case-card" id={`case-${example.id}`} aria-label={example.title}>
      <div className="panel-header">
        <div><h3>{example.title}</h3><code className="case-id">{example.id}</code>{example.severity === "critical" && " · Critical"}</div>
        <span className={`status status-${status}`}>{status}</span>
      </div>
      <div className="evaluation-grid case-evidence">
        <div>
          <h4>Expected behavior</h4>
          {example.expected.behavior.length > 0 && (
            <ul>{example.expected.behavior.map((item, index) => <li key={index}>{item}</li>)}</ul>
          )}
          {example.expected.reference_answer === null ? <p>
            {example.evidence?.require_exact_match === false ? "This case uses the declared evidence checks." : "No reference answer."}
          </p> : (
            <pre>{example.expected.reference_answer || "(blank reference)"}</pre>
          )}
        </div>
        <div>
          <h4>{result.attempts.some((item) => item.repeat > 1) ? "Actual output for repeat 1" : "Actual output"}</h4>
          {attempt?.output == null ? <p>Output unavailable.</p> : (
            <pre>{attempt.output || "(empty output)"}</pre>
          )}
          {attempt?.error && <p className="alert">{attempt.error.message}</p>}
          {attempt && (
            <p className="form-note">
              Attempt {attempt.number} · {attempt.status}
              {attempt.requested_model_id && <><br />Requested {attempt.requested_model_id}<br />
                Reported {attempt.reported_model_id ?? "unavailable"}</>}
              {attempt.http_status != null && <><br />HTTP {attempt.http_status}</>}
            </p>
          )}
        </div>
      </div>
      {grades.length > 0 && <ul className="grade-list" aria-label="Grades">
        {grades.map((grade) => (
          <li key={grade.grader_version_id}>
            <strong>{grade.grader_version_id}</strong>
            <span className="form-note">
              {grade.score === null
                ? grade.status.replaceAll("_", " ")
                : `${Math.round(grade.score * 100)}% · ${grade.passed ? "pass" : "fail"}`}
            </span>
            <p>{grade.reason}</p>
            {grade.evidence && <blockquote>{grade.evidence}</blockquote>}
            {grade.requested_model_id && (
              <p className="form-note">
                Requested {grade.requested_model_id} · Reported {grade.reported_model_id ?? "unavailable"}
              </p>
            )}
          </li>
        ))}
      </ul>}
      {result.attempts.length > 0 && <details>
        <summary>Attempt trace ({result.attempts.length})</summary>
        <ul className="grade-list">
          {result.attempts.map((item) => <AttemptTrace key={`${item.repeat}-${item.number}`} attempt={item} />)}
        </ul>
      </details>}
      {result.attempts.map((item) => <EvidenceExplorer
        key={`${item.repeat}-${item.number}`} token={token} attempt={item}
        anchorId={traceAnchor(example.id, item.repeat, item.number)}
        path={`${casePath}/attempts/${item.repeat}/${item.number}/trace`}
        review={result.evidence.find((entry) => entry.repeat === item.repeat && entry.number === item.number)}
        onChange={onTraceChange}
      />)}
      <details>
        <summary>Input messages</summary>
        {example.input.messages.map((message, index) => (
          <div key={index}><strong>{message.role}</strong><pre>{message.content}</pre></div>
        ))}
      </details>
      {terminal && (status === "fail" || status === "error") && <ReviewPanel casePath={casePath} token={token} />}
    </article>
  );
}

function ComparisonPanel({ run, token, onCompare }: {
  run: RunDetail; token: string; onCompare: (baseline: string) => void;
}) {
  const [baselines, setBaselines] = useState<Run[]>([]);
  const [baseline, setBaseline] = useState(run.manifest.baseline_run_id ?? "");
  const [comparison, setComparison] = useState<RunComparison | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    request<Catalog>(`/projects/${run.project_id}/evaluation`, token, { signal: controller.signal })
      .then((catalog) => setBaselines(catalog.runs.filter((item) =>
        item.id !== run.id && item.status === "completed" && item.manifest.dataset.version_id === run.manifest.dataset.version_id,
      )))
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(errorMessage(err, "Unable to load baseline runs."));
      });
    return () => controller.abort();
  }, [run.id, run.project_id, run.manifest.dataset.version_id, token]);

  async function compare() {
    setBusy(true);
    setComparison(null);
    setError("");
    try {
      const result = await request<RunComparison>(
        `/runs/${run.id}/comparison?baseline_run_id=${encodeURIComponent(baseline)}`, token,
      );
      setComparison(result);
      onCompare(result.baseline_run_id);
    } catch (err) {
      setError(errorMessage(err, "Unable to compare runs."));
    } finally {
      setBusy(false);
    }
  }

  return <section className="panel target-fields" aria-labelledby="comparison-heading">
    <h2 id="comparison-heading">Baseline comparison</h2>
    <label htmlFor="comparison-baseline">Completed run on this dataset version</label>
    <select id="comparison-baseline" value={baseline} disabled={busy} onChange={(event) => {
      setBaseline(event.target.value);
      setComparison(null);
      setError("");
      onCompare(run.manifest.baseline_run_id ?? "");
    }}>
      <option value="">Choose a baseline</option>
      {run.manifest.baseline_run_id && !baselines.some((item) => item.id === run.manifest.baseline_run_id) && (
        <option value={run.manifest.baseline_run_id}>Frozen baseline {run.manifest.baseline_run_id}</option>
      )}
      {baselines.map((item) => <option key={item.id} value={item.id}>
        {item.manifest.target.name} · v{item.manifest.target.version} · {new Date(item.created_at).toLocaleString()}
      </option>)}
    </select>
    <button type="button" className="secondary" disabled={busy || !baseline} onClick={() => void compare()}>
      Compare runs
    </button>
    {error && <p className="alert" role="alert">{error}</p>}
    {comparison && <>
      <Link href={`/runs/${comparison.baseline_run_id}`}>View baseline run</Link>
      <p>Planned-case pass rate went from {percent(comparison.baseline_pass_rate)} to {percent(comparison.candidate_pass_rate)}.</p>
      {comparison.changed_cases.length === 0 ? <p>No case results changed.</p> : (
        <ul className="grade-list" aria-label="Changed cases">
          {comparison.changed_cases.map((change) => <li key={change.case_id}>
            <a href={`#case-${change.case_id}`}>{change.title}</a> · {change.baseline_status} → {change.candidate_status}
            <div className="evaluation-grid case-evidence">
              <div><h4>Baseline outputs</h4>{change.baseline_outputs.map((output, index) => <pre key={index}>{output ?? "Unavailable"}</pre>)}</div>
              <div><h4>Candidate outputs</h4>{change.candidate_outputs.map((output, index) => <pre key={index}>{output ?? "Unavailable"}</pre>)}</div>
            </div>
          </li>)}
        </ul>
      )}
    </>}
  </section>;
}

export default function RunView({ runId }: { runId: string }) {
  const { token } = useAccess();
  return token ? <RunResults key={runId} token={token} runId={runId} /> : (
    <>
      <Link className="back-link" href="/">Projects</Link>
      <h1>Evaluation run</h1>
      <AccessForm />
    </>
  );
}

function RunResults({ token, runId }: { token: string; runId: string }) {
  const router = useRouter();
  const [run, setRun] = useState<RunDetail | null>(null);
  const [loadError, setLoadError] = useState("");
  const [actionError, setActionError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [reportBaseline, setReportBaseline] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let retry = false;

    async function load() {
      try {
        const result = await request<RunDetail>(`/runs/${runId}`, token, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setRun(result);
        setLoadError("");
        retry = isRunPending(result.status);
      } catch (err) {
        if (controller.signal.aborted) return;
        setLoadError(errorMessage(err, "Unable to load the run."));
      }
      if (retry) timer = setTimeout(load, 1500);
    }

    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [runId, token, refresh]);

  async function perform(action: () => Promise<void>, fallback: string) {
    setBusy(true);
    setActionError("");
    try {
      await action();
    } catch (err) {
      setActionError(errorMessage(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  if (!run) return (
    <>
      <Link className="back-link" href="/">Projects</Link>
      <h1>Evaluation run</h1>
      {loadError ? <>
        <p className="alert" role="alert">{loadError}</p>
        <button type="button" className="secondary" onClick={() => setRefresh((value) => value + 1)}>Retry</button>
      </> : <p>Loading run…</p>}
    </>
  );

  const totals = { pass: 0, fail: 0, error: 0, skipped: 0 };
  for (const result of run.cases) {
    if (result.status !== "pending" && result.status !== "running") {
      totals[result.status] += 1;
    }
  }
  const processed = totals.pass + totals.fail + totals.error;
  const terminal = !isRunPending(run.status);
  const { target, dataset, deterministic_grader, judge, judge_grader, execution, prompt_trial } = run.manifest;
  const systemPrompt = prompt_trial?.system_prompt ?? target.system_prompt;

  return (
    <>
      <Link className="back-link" href={`/projects/${run.project_id}`}>Back to project</Link>
      <h1>{dataset.name}</h1>
      <div className="evaluation-stack">
        <section className="panel run-summary" aria-labelledby="run-progress">
          <div className="panel-header">
            <h2 id="run-progress">Run progress</h2>
            <div className="actions">
              {!terminal && <button type="button" className="secondary" disabled={busy || run.status === "cancelling"}
                onClick={() => void perform(async () => {
                  await post(`/runs/${runId}/cancel`, token);
                  setRefresh((value) => value + 1);
                }, "Unable to cancel the evaluation.")}>Cancel run</button>}
              {terminal && !prompt_trial && <button type="button" className="secondary" disabled={busy}
                onClick={() => void perform(async () => {
                  const result = await post<Run>(`/runs/${runId}/rerun`, token);
                  router.push(`/runs/${result.id}`);
                }, "Unable to rerun the evaluation.")}>Rerun frozen plan</button>}
              {terminal && <button type="button" className="secondary" disabled={busy}
                onClick={() => setRefresh((value) => value + 1)}>Refresh evidence</button>}
              <button type="button" className="secondary" disabled={busy}
                onClick={() => void perform(async () => {
                  const exported = await request<RunDetail>(`/runs/${runId}/export`, token);
                  saveDownload(new Blob([JSON.stringify(exported, null, 2)], { type: "application/json" }), `evalforge-${runId}.json`);
                }, "Unable to export the evaluation.")}>Export JSON</button>
            </div>
          </div>
          <div className="run-progress" role="status">
            <span className={`status status-${run.status}`}>{run.status.replaceAll("_", " ")}</span>
            <span>{processed} of {dataset.case_count} cases processed</span>
          </div>
          <progress aria-label="Cases processed" value={processed} max={dataset.case_count} />
          <p className="outcomes">{totals.pass} passed<span>·</span>{totals.fail} failed<span>·</span>{totals.error} errors
            {totals.skipped > 0 && <><span>·</span>{totals.skipped} skipped</>}
          </p>
          <p>Release verdict <span className={`status status-${run.result.verdict}`}>{run.result.verdict}</span></p>
          <p className="form-note">{run.result.fully_graded_repeats} of {run.result.planned_repeats} repeats fully graded · {percent(run.result.planned_case_pass_rate)} of planned cases passed</p>
          {run.result.reasons.length > 0 && <ul>{run.result.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>}
          {run.result.blocked_critical_case_ids.length > 0 && terminal && <p>
            Critical cases needing review {run.result.blocked_critical_case_ids.map((id, index) => (
              <span key={id}>{index > 0 && ", "}<a href={`#case-${id}`}>{id}</a></span>
            ))}
          </p>}
          {run.error && <p className="alert" role="alert">{run.error.message}</p>}
          {loadError && <p className="alert" role="alert">{loadError}</p>}
          {actionError && <p className="alert" role="alert">{actionError}</p>}
          <details>
            <summary>Latency, usage, and cost</summary>
            <dl className="manifest">
              <dt>Run duration</dt><dd>{run.metrics.duration_seconds == null ? "Unavailable" : `${run.metrics.duration_seconds.toFixed(1)} s`}</dd>
              <dt>Average measured target latency</dt><dd>{run.metrics.target_latency_ms_average == null ? "Unavailable" : `${run.metrics.target_latency_ms_average.toFixed(1)} ms`}</dd>
              <dt>Reported tokens</dt><dd>{run.metrics.input_tokens ?? "Unavailable"} input · {run.metrics.output_tokens ?? "Unavailable"} output</dd>
              <dt>Estimated total cost</dt><dd>{dollars(run.metrics.estimated_cost_usd)}</dd>
              {run.metrics.unknown_cost_calls > 0 && <><dt>Calls with unknown cost</dt><dd>{run.metrics.unknown_cost_calls} of {run.metrics.external_calls} · Known subtotal {dollars(run.metrics.known_cost_usd)}</dd></>}
            </dl>
          </details>
          <details>
            <summary>Frozen run manifest</summary>
            <dl className="manifest">
              <dt>Run ID</dt><dd><code>{run.id}</code></dd>
              {run.rerun_of_id && <><dt>Original run</dt><dd><Link href={`/runs/${run.rerun_of_id}`}>{run.rerun_of_id}</Link></dd></>}
              <dt>Target revision</dt><dd>{target.name} · v{target.version} · {target.model_id ?? target.http?.endpoint_id}</dd>
              {prompt_trial && <><dt>Optimization trial</dt><dd>{prompt_trial.stage.replaceAll("_", " ")} · {prompt_trial.candidate_id ? "Candidate" : "Baseline"}</dd></>}
              {systemPrompt && <><dt>System prompt</dt><dd><pre>{systemPrompt}</pre></dd></>}
              {!!target.constraints?.length && <><dt>Fixed constraints</dt><dd><ul>{target.constraints.map(
                (constraint, index) => <li key={index}>{constraint}</li>,
              )}</ul></dd></>}
              {target.http && <><dt>HTTP target</dt><dd>POST {target.http.url}</dd>
                <dt>Response path</dt><dd>{target.http.response_path}</dd></>}
              <dt>Dataset version</dt><dd>{dataset.name} · v{dataset.version}</dd>
              <dt>Deterministic grader</dt><dd>{deterministic_grader}</dd>
              {judge && <>
                <dt>Rubric judge</dt><dd>{judge_grader} · {judge.model_id} · {Math.round(judge.pass_threshold * 100)}% threshold</dd>
                <dt>Rubric</dt><dd>{judge.rubric}</dd>
              </>}
              <dt>Execution policy</dt>
              <dd>{target.http ? `${target.http.timeout_seconds}s HTTP timeout` : `${execution.timeout_seconds}s model timeout`} · Up to {execution.max_attempts} attempts · {execution.repeats_per_case} repeats per case</dd>
              <dt>Budget</dt><dd>{run.manifest.budget.max_duration_seconds ? `${run.manifest.budget.max_duration_seconds}s` : "No time limit"} · {run.manifest.budget.max_cost_usd ? dollars(run.manifest.budget.max_cost_usd) : "No cost limit"}</dd>
              <dt>Minimum pass rate</dt><dd>{percent(run.manifest.release.minimum_pass_rate)}</dd>
            </dl>
          </details>
        </section>
        {run.status === "completed" && <ComparisonPanel key={run.id} run={run} token={token} onCompare={setReportBaseline} />}
        {terminal && <ReportPanel key={`${run.id}-${reportBaseline}-${refresh}`} runId={runId} token={token}
          baseline={reportBaseline} refresh={refresh} />}
        <h2>Case results</h2>
        {run.cases.map((result) => <CaseCard key={result.case.id} result={result} runId={runId} token={token} terminal={terminal}
          onTraceChange={() => setRefresh((value) => value + 1)} />)}
      </div>
    </>
  );
}

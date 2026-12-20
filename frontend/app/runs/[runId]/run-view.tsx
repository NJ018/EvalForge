"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { AccessForm, useAccess } from "../../access";
import { errorMessage, post, request } from "../../api";
import type { CaseResult, Run, RunDetail } from "../../evaluation-types";

function CaseCard({ result }: { result: CaseResult }) {
  const { case: example, attempt, grades, status } = result;
  return (
    <article className="panel case-card" aria-label={example.title}>
      <div className="panel-header">
        <div><h3>{example.title}</h3><code className="case-id">{example.id}</code></div>
        <span className={`status status-${status}`}>{status}</span>
      </div>
      <div className="evaluation-grid case-evidence">
        <div>
          <h4>Expected behavior</h4>
          {example.expected.behavior.length > 0 && (
            <ul>{example.expected.behavior.map((item, index) => <li key={index}>{item}</li>)}</ul>
          )}
          {example.expected.reference_answer === null ? <p>No reference answer.</p> : (
            <pre>{example.expected.reference_answer || "(blank reference)"}</pre>
          )}
        </div>
        <div>
          <h4>Actual output</h4>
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
      <details>
        <summary>Input messages</summary>
        {example.input.messages.map((message, index) => (
          <div key={index}><strong>{message.role}</strong><pre>{message.content}</pre></div>
        ))}
      </details>
    </article>
  );
}

export default function RunView({ runId }: { runId: string }) {
  const { token } = useAccess();
  return token ? <RunResults token={token} runId={runId} /> : (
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
  const [rerunError, setRerunError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);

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
        retry = result.status === "queued" || result.status === "running";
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

  async function rerun() {
    setBusy(true);
    setRerunError("");
    try {
      const result = await post<Run>(`/runs/${runId}/rerun`, token);
      router.push(`/runs/${result.id}`);
    } catch (err) {
      setRerunError(errorMessage(err, "Unable to rerun the evaluation."));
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

  const totals = { pass: 0, fail: 0, error: 0 };
  for (const result of run.cases) {
    if (result.status === "pass" || result.status === "fail" || result.status === "error") {
      totals[result.status] += 1;
    }
  }
  const processed = totals.pass + totals.fail + totals.error;
  const terminal = run.status === "completed" || run.status === "failed";
  const { target, dataset, deterministic_grader, judge, judge_grader, execution } = run.manifest;

  return (
    <>
      <Link className="back-link" href={`/projects/${run.project_id}`}>Back to project</Link>
      <h1>{dataset.name}</h1>
      <div className="evaluation-stack">
        <section className="panel run-summary" aria-labelledby="run-progress">
          <div className="panel-header">
            <h2 id="run-progress">Run progress</h2>
            <button type="button" className="secondary" onClick={rerun} disabled={busy || !terminal}>
              {busy ? "Queueing…" : "Rerun frozen plan"}
            </button>
          </div>
          <div className="run-progress" role="status">
            <span className={`status status-${run.status}`}>{run.status}</span>
            <span>{processed} of {dataset.case_count} cases processed</span>
          </div>
          <progress aria-label="Cases processed" value={processed} max={dataset.case_count} />
          <p className="outcomes">{totals.pass} passed<span>·</span>{totals.fail} failed<span>·</span>{totals.error} errors</p>
          {run.error && <p className="alert" role="alert">{run.error.message}</p>}
          {loadError && <p className="alert" role="alert">{loadError}</p>}
          {rerunError && <p className="alert" role="alert">{rerunError}</p>}
          <details>
            <summary>Frozen run manifest</summary>
            <dl className="manifest">
              <dt>Run ID</dt><dd><code>{run.id}</code></dd>
              {run.rerun_of_id && <><dt>Original run</dt><dd><Link href={`/runs/${run.rerun_of_id}`}>{run.rerun_of_id}</Link></dd></>}
              <dt>Target revision</dt><dd>{target.name} · v{target.version} · {target.model_id ?? target.http?.endpoint_id}</dd>
              {target.http && <><dt>HTTP target</dt><dd>POST {target.http.url}</dd>
                <dt>Response path</dt><dd>{target.http.response_path}</dd></>}
              <dt>Dataset version</dt><dd>{dataset.name} · v{dataset.version}</dd>
              <dt>Deterministic grader</dt><dd>{deterministic_grader}</dd>
              {judge && <>
                <dt>Rubric judge</dt><dd>{judge_grader} · {judge.model_id} · {Math.round(judge.pass_threshold * 100)}% threshold</dd>
                <dt>Rubric</dt><dd>{judge.rubric}</dd>
              </>}
              <dt>Execution policy</dt>
              <dd>{target.http ? `${target.http.timeout_seconds}s HTTP timeout` : `${execution.timeout_seconds}s model timeout`} · {execution.max_attempts} attempt · fallback disabled</dd>
            </dl>
          </details>
        </section>
        <h2>Case results</h2>
        {run.cases.map((result) => <CaseCard key={result.case.id} result={result} />)}
      </div>
    </>
  );
}

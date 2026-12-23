"use client";

import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { errorMessage, post, request } from "../../api";
import { spendSummary } from "../../costs";
import type { Catalog } from "../../evaluation-types";
import type { Calibration, CalibrationSuite } from "../../refinement-types";

function rate(value: number | null) {
  return value === null ? "Unavailable" : `${(value * 100).toFixed(1)}%`;
}

export default function CalibrationPanel({ projectPath, token, models }: {
  projectPath: string; token: string; models: Catalog["models"];
}) {
  const path = `${projectPath}/calibration`;
  const [open, setOpen] = useState(false);
  const [suites, setSuites] = useState<CalibrationSuite[]>([]);
  const [suiteId, setSuiteId] = useState("");
  const [labels, setLabels] = useState("");
  const [jobs, setJobs] = useState<Calibration[]>([]);
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const selected = suiteId || suites[0]?.id || "";

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    request<CalibrationSuite[]>(path, token, { signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) setSuites(value); })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(errorMessage(err, "Unable to load calibration suites."));
      });
    return () => controller.abort();
  }, [open, path, token]);

  useEffect(() => {
    if (!open || !selected) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function load() {
      try {
        const value = await request<Calibration[]>(`${path}/${selected}/jobs`, token, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setJobs(value);
        if (value.some((job) => job.status === "queued" || job.status === "running")) timer = setTimeout(load, 1500);
      } catch (err) {
        if (!controller.signal.aborted) setError(errorMessage(err, "Unable to load calibration results."));
      }
    }
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [open, path, refresh, selected, token]);

  async function perform(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await action(); }
    catch (err) { setError(errorMessage(err, "Calibration request failed.")); }
    finally { setBusy(false); }
  }

  function saveSuite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void perform(async () => {
      const examples: unknown = JSON.parse(labels);
      const result = await post<CalibrationSuite>(path, token, { name: form.get("name"), examples });
      setSuites((current) => [result, ...current]);
      setJobs([]);
      setSuiteId(result.id);
    });
  }

  function calibrate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void perform(async () => {
      const result = await post<Calibration>(`${path}/${selected}/jobs`, token, {
        judge: {
          model_id: form.get("model"), rubric: form.get("rubric"),
          pass_threshold: Number(form.get("threshold")),
        },
        max_cost_usd: form.get("cost"),
      });
      setJobs((previous) => [result, ...previous]);
      setRefresh((value) => value + 1);
    });
  }

  return <details className="panel draft-panel"
    onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>Judge calibration</summary>
    {open && <div className="target-fields">
      {error && <p className="alert" role="alert">{error}</p>}
      <div className="evaluation-grid">
        <form onSubmit={saveSuite}>
          <h3>Save human labels</h3>
          <label htmlFor="calibration-name">Calibration suite name</label>
          <input id="calibration-name" name="name" maxLength={120} required />
          <label htmlFor="calibration-labels">Human-labeled examples (JSON array)</label>
          <textarea id="calibration-labels" className="jsonl" rows={7} value={labels}
            onChange={(event) => setLabels(event.target.value)} required spellCheck={false} />
          <div className="actions">
            <button type="submit" disabled={busy}>Save calibration suite</button>
            <button type="button" className="secondary" disabled={busy} onClick={() => void perform(async () => {
              const response = await fetch("/fixtures/calibration-labels.json");
              if (!response.ok) throw new Error("Unable to load the calibration example.");
              setLabels(await response.text());
            })}>Load calibration example</button>
          </div>
        </form>
        <form onSubmit={calibrate}>
          <h3>Compare a judge with human labels</h3>
          <label htmlFor="calibration-suite">Frozen label suite</label>
          <select id="calibration-suite" value={selected} onChange={(event) => {
            setJobs([]);
            setSuiteId(event.target.value);
          }}>
            {!suites.length && <option value="">Save a label suite first</option>}
            {suites.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.examples.length} examples</option>)}
          </select>
          <label htmlFor="calibration-model">Judge model</label>
          <select id="calibration-model" name="model">
            {models.map((model) => <option key={model.id} value={model.id}>{model.display_name ?? model.id}</option>)}
          </select>
          <label htmlFor="calibration-rubric">Rubric</label>
          <textarea id="calibration-rubric" name="rubric" rows={3} maxLength={4000}
            defaultValue="Apply the same criteria to both answers and use the supplied reference." required />
          <label htmlFor="calibration-threshold">Judge pass threshold</label>
          <input id="calibration-threshold" name="threshold" type="number" min={0} max={1} step="any" defaultValue={0.7} required />
          <label htmlFor="calibration-cost">Estimated cost limit (USD)</label>
          <input id="calibration-cost" name="cost" type="number" min="0.00000001" max="10000" step="0.00000001" defaultValue="1" required />
          <button type="submit" disabled={busy || !selected || !models.length}>Run judge calibration</button>
        </form>
      </div>
      {jobs.map((job) => <section className="panel target-fields" aria-label="Calibration result" key={job.id}>
        <div className="panel-header">
          <h3>{job.judge.model_id} · {new Date(job.created_at).toLocaleString()}</h3>
          <span className={`status status-${job.status}`}>{job.status}</span>
        </div>
        {job.error && <p className="alert">{job.error.message}</p>}
        <details>
          <summary>Frozen rubric and grader revisions</summary>
          <p>{job.judge.rubric}</p>
          <p className="form-note">{job.grader_version} · {job.pairwise_version} · {rate(job.judge.pass_threshold)} pass threshold</p>
        </details>
        <dl className="manifest report-stats">
          <div><dt>Pointwise agreement</dt><dd>{rate(job.agreement.pointwise_agreement)} · {job.agreement.pointwise_graded} of {job.agreement.pointwise_planned}</dd></div>
          <div><dt>Cohen’s kappa</dt><dd>{job.agreement.cohen_kappa?.toFixed(2) ?? "Unavailable"}</dd></div>
          <div><dt>Mean absolute score error</dt><dd>{job.agreement.mean_absolute_error?.toFixed(2) ?? "Unavailable"}</dd></div>
          <div><dt>Pairwise agreement</dt><dd>{rate(job.agreement.pairwise_agreement)} · {job.agreement.compared_orders} orders</dd></div>
          <div><dt>Swapped-order disagreements</dt><dd>{rate(job.agreement.swap_disagreement)} · {job.agreement.complete_pairs} complete pairs</dd></div>
          <div><dt>First position preferred</dt><dd>{rate(job.agreement.first_position_preference)} · {job.agreement.decisive_orders} decisive orders</dd></div>
        </dl>
        {job.spend && <p className="form-note">Judge cost · {spendSummary(job.spend, job.max_cost_usd)}</p>}
        {job.agreement.summary.map((item) => <p key={item}>{item}</p>)}
        {job.observations.length > 0 && <details>
          <summary>Recorded judgments ({job.observations.length})</summary>
          <ul className="grade-list">
            {job.observations.map((entry) => <li key={entry.example_id}>
              <strong>{entry.example_id}</strong>
              {job.agreement.disagreement_ids.includes(entry.example_id) && " · Disagreement"}
              {entry.point_reason && <p>{entry.point_reason}</p>}
              {entry.orders.map((order) => <p key={order.first}>
                {order.first} shown first · Preferred {order.preference ?? "unavailable"} · {order.reason}
                {order.reported_model_id && <> · {order.reported_model_id}</>}
              </p>)}
            </li>)}
          </ul>
        </details>}
      </section>)}
    </div>}
  </details>;
}

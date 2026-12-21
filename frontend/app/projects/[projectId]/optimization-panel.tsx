"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { errorMessage, post, request } from "../../api";
import { isRunPending } from "../../evaluation-types";
import type { CaseResult, Catalog, RunDetail, Target } from "../../evaluation-types";
import type { RunScore, Study, StudySummary, TrialComparison } from "../../refinement-types";

function percentage(value: number) {
  return `${(value * 100).toFixed(1)}%`;
}

function cost(value: string | null) {
  return value === null ? "Unavailable" : `$${Number(value).toLocaleString(undefined, { maximumFractionDigits: 8 })}`;
}

function isActive(study: Study) {
  return study.rounds.some((item) => item.status === "queued" || item.status === "running") ||
    [study.held_out_baseline, study.held_out_candidate, ...study.candidates.map((item) => item.development)]
      .some((run) => run !== null && isRunPending(run.status));
}

function Score({ name, result }: { name: string; result: RunScore }) {
  return <div>
    <strong><Link href={`/runs/${result.id}`}>{name}</Link></strong>
    <p className="form-note">
      {result.status.replaceAll("_", " ")} · Gate {result.verdict} · {percentage(result.pass_rate)} passed · {result.fully_graded_repeats}/{result.planned_repeats} graded
    </p>
    <p className="form-note">
      Estimated cost {cost(result.metrics.estimated_cost_usd)} · Mean target latency {result.metrics.target_latency_ms_average == null ? "Unavailable" : `${result.metrics.target_latency_ms_average.toFixed(1)} ms`}
    </p>
  </div>;
}

function Comparison({ result }: { result: TrialComparison }) {
  return <>
    <div className="evaluation-grid">
      <Score name="Baseline run" result={result.baseline} />
      <Score name="Candidate run" result={result.candidate} />
    </div>
    <p>
      {result.changed_case_ids.length} changed · {result.improvements.length} improved · {result.regressions.length} regressed
    </p>
    <div className="report-links">
      {result.regressions.map((id) => <Link href={`/runs/${result.candidate.id}#case-${id}`} key={id}>{id}</Link>)}
    </div>
  </>;
}

type Props = { projectPath: string; token: string; models: Catalog["models"]; catalog: Catalog; onPromote: (target: Target) => void };

export default function OptimizationPanel({ projectPath, token, models, catalog, onPromote }: Props) {
  const path = `${projectPath}/optimization`;
  const [open, setOpen] = useState(false);
  const [studies, setStudies] = useState<StudySummary[]>([]);
  const [studyId, setStudyId] = useState("");
  const [study, setStudy] = useState<Study | null>(null);
  const [baselineId, setBaselineId] = useState("");
  const [failures, setFailures] = useState<CaseResult[]>([]);
  const [selectedFailures, setSelectedFailures] = useState<string[]>([]);
  const [candidateId, setCandidateId] = useState("");
  const [selectionNote, setSelectionNote] = useState("");
  const [approvalNote, setApprovalNote] = useState("");
  const [count, setCount] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const selectedStudy = studyId || studies[0]?.id || "";
  const baselines = catalog.runs.filter((run) =>
    run.status === "completed" && !run.manifest.prompt_trial && run.manifest.target.model_id &&
    (run.manifest.dataset.splits ?? ["development"]).every((part) => part === "development"),
  );
  const holdout = catalog.datasets.filter((item) =>
    item.splits?.length === 1 && item.splits[0] === "held_out",
  );

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    request<StudySummary[]>(path, token, { signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) setStudies(value); })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(errorMessage(err, "Unable to load optimization studies."));
      });
    return () => controller.abort();
  }, [open, path, token]);

  useEffect(() => {
    if (!open || !baselineId) return;
    const controller = new AbortController();
    request<RunDetail>(`/runs/${baselineId}`, token, { signal: controller.signal })
      .then((value) => {
        if (controller.signal.aborted) return;
        const observed = value.cases.filter((item) => item.status === "fail" || item.status === "error");
        setFailures(observed);
        setSelectedFailures(observed.slice(0, 1).map((item) => item.case.id));
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(errorMessage(err, "Unable to load development failures."));
      });
    return () => controller.abort();
  }, [baselineId, open, token]);

  useEffect(() => {
    if (!open || !selectedStudy) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function load() {
      try {
        const value = await request<Study>(`${path}/${selectedStudy}`, token, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setStudy(value);
        if (isActive(value)) timer = setTimeout(load, 1500);
      } catch (err) {
        if (!controller.signal.aborted) setError(errorMessage(err, "Unable to load the optimization study."));
      }
    }
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [open, path, refresh, selectedStudy, token]);

  async function perform(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await action(); }
    catch (err) { setError(errorMessage(err, "Optimization request failed.")); }
    finally { setBusy(false); }
  }

  function createStudy(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void perform(async () => {
      const value = await post<Study>(path, token, {
        development_run_id: baselineId,
        held_out_version_id: form.get("held-out"),
        failure_case_ids: selectedFailures,
        optimizer_model_id: form.get("model"),
        max_rounds: Number(form.get("rounds")),
        max_candidates: Number(form.get("candidates")),
        max_cost_usd: form.get("cost"),
      });
      setStudies((items) => [value, ...items]);
      setStudyId(value.id);
      setStudy(value);
      setCandidateId("");
      setSelectionNote("");
      setApprovalNote("");
    });
  }

  function update(action: string, body: object = {}) {
    if (!study) return;
    void perform(async () => {
      const value = await post<Study>(`${path}/${study.id}/${action}`, token, body);
      setStudy(value);
      setRefresh((previous) => previous + 1);
    });
  }

  const pending = busy || (study ? isActive(study) : false);

  return <details className="panel draft-panel" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>Prompt optimization</summary>
    {open && <div className="target-fields">
      {error && <p className="alert" role="alert">{error}</p>}
      <details>
        <summary>Start a new study</summary>
        <form className="evidence-actions" onSubmit={createStudy}>
          <label htmlFor="optimization-baseline">Completed direct-model development baseline</label>
          <select id="optimization-baseline" value={baselineId} required onChange={(event) => {
            setFailures([]);
            setSelectedFailures([]);
            setBaselineId(event.target.value);
          }}>
            <option value="">Choose a development run</option>
            {baselines.map((run) => <option key={run.id} value={run.id}>
              {run.manifest.target.name} · {run.manifest.dataset.name} · {new Date(run.created_at).toLocaleString()}
            </option>)}
          </select>
          {failures.length > 0 && <fieldset>
            <legend>Development failures to address (up to six)</legend>
            {failures.map((item) => <label className="checkbox" key={item.case.id}>
              <input type="checkbox" checked={selectedFailures.includes(item.case.id)}
                disabled={selectedFailures.length >= 6 && !selectedFailures.includes(item.case.id)}
                onChange={(event) => setSelectedFailures((current) => event.target.checked
                  ? [...current, item.case.id] : current.filter((id) => id !== item.case.id))} />
              {item.case.title}
            </label>)}
          </fieldset>}
          <label htmlFor="optimization-held-out">Separate held-out dataset version</label>
          <select id="optimization-held-out" name="held-out" required>
            <option value="">Choose a held-out version</option>
            {holdout.map((item) => <option key={item.version_id} value={item.version_id}>{item.name} · v{item.version}</option>)}
          </select>
          <label htmlFor="optimization-model">Optimizer model</label>
          <select id="optimization-model" name="model">
            {models.map((item) => <option key={item.id} value={item.id}>{item.display_name ?? item.id}</option>)}
          </select>
          <div className="evaluation-grid">
            <label>Generation rounds
              <input name="rounds" type="number" min={1} max={3} defaultValue={2} required />
            </label>
            <label>Total candidates
              <input name="candidates" type="number" min={1} max={6} defaultValue={4} required />
            </label>
          </div>
          <label htmlFor="optimization-cost">Study cost limit (USD)</label>
          <input id="optimization-cost" name="cost" type="number" min="0.00000001" max="10000" step="0.00000001" defaultValue="2" required />
          <button type="submit" disabled={busy || !selectedFailures.length || !holdout.length || !models.length}>Create optimization study</button>
        </form>
      </details>
      {studies.length > 0 && <>
        <label htmlFor="optimization-study">Saved studies</label>
        <select id="optimization-study" value={selectedStudy} onChange={(event) => {
          setStudy(null);
          setCandidateId("");
          setSelectionNote("");
          setApprovalNote("");
          setStudyId(event.target.value);
        }}>
          {studies.map((item) => <option value={item.id} key={item.id}>{new Date(item.created_at).toLocaleString()} · {item.optimizer_model_id}</option>)}
        </select>
      </>}
      {study && <>
        <p className="form-note">
          {study.rounds.length} of {study.max_rounds} rounds · {study.candidates.length} of {study.max_candidates} candidates ·
          {" "}{cost(study.spend.known_cost_usd)} known cost of {cost(study.max_cost_usd)}
          {study.spend.cost_unavailable && " · Some call costs are unavailable"}
        </p>
        {study.constraints.length > 0 && <details>
          <summary>Fixed target constraints</summary>
          <ul>{study.constraints.map((text, index) => <li key={index}>{text}</li>)}</ul>
        </details>}
        {study.rounds.map((round, index) => <p className="form-note" key={round.id}>
          Round {index + 1} · {round.status}{round.error && ` · ${round.error.message}`}
        </p>)}
        {!study.selection && study.rounds.length < study.max_rounds && study.candidates.length < study.max_candidates && <div className="actions">
          <label>Candidate count
            <input type="number" min={1} max={study.max_candidates - study.candidates.length} value={count}
              onChange={(event) => setCount(Number(event.target.value))} />
          </label>
          <button type="button" disabled={pending || study.spend.cost_unavailable || !Number.isInteger(count)
            || count < 1 || count > study.max_candidates - study.candidates.length}
            onClick={() => update("rounds", { count })}>Generate prompt candidates</button>
        </div>}
        {study.candidates.map((item, index) => <section className="panel target-fields" key={item.id}>
          <h3>Candidate {index + 1}{study.selection?.candidate_id === item.id && " · Frozen selection"}</h3>
          <p>{item.rationale}</p>
          <div className="report-links">{item.source_case_ids.map((id) => <Link key={id}
            href={`/runs/${study.development_run_id}#case-${id}`}>{id}</Link>)}</div>
          <details>
            <summary>System prompt diff</summary>
            <pre>{item.diff}</pre>
          </details>
          {item.development && <Score name="Development evaluation" result={item.development} />}
          {!study.selection && !item.development && <button type="button" className="secondary"
            disabled={pending || study.spend.cost_unavailable}
            onClick={() => update(`candidates/${item.id}/evaluate`)}>Evaluate development cases</button>}
          {!study.selection && item.development?.status === "completed"
            && item.development.fully_graded_repeats === item.development.planned_repeats && (
            <label className="checkbox">
              <input type="radio" name="optimization-candidate" checked={candidateId === item.id}
                onChange={() => setCandidateId(item.id)} />
              Select this candidate
            </label>
          )}
        </section>)}
        {!study.selection && candidateId && <>
          <label htmlFor="selection-note">Reason for selecting this candidate</label>
          <textarea id="selection-note" rows={3} maxLength={2000} value={selectionNote}
            onChange={(event) => setSelectionNote(event.target.value)} />
          <button type="button" disabled={pending || !selectionNote.trim()}
            onClick={() => update("select", { candidate_id: candidateId, note: selectionNote })}>Freeze candidate selection</button>
        </>}
        {study.selection && <section className="panel target-fields">
          <h3>Frozen selection</h3>
          <p>{study.selection.note}</p>
          <Comparison result={study.selection.development} />
          {!study.held_out_baseline && <button type="button" disabled={pending || study.spend.cost_unavailable}
            onClick={() => update("held-out")}>Run held-out comparison</button>}
        </section>}
        {(study.held_out_baseline || study.held_out_candidate) && <section className="panel target-fields">
          <h3>Held-out comparison</h3>
          {study.held_out_comparison ? <Comparison result={study.held_out_comparison} /> : <>
            {study.held_out_baseline && <Score name="Held-out baseline" result={study.held_out_baseline} />}
            {study.held_out_candidate && <Score name="Held-out candidate" result={study.held_out_candidate} />}
          </>}
          {study.held_out_comparison?.candidate.verdict === "pass" && !study.approval && <>
            <label htmlFor="approval-note">Human approval note</label>
            <textarea id="approval-note" rows={3} maxLength={2000} value={approvalNote}
              onChange={(event) => setApprovalNote(event.target.value)} />
            <button type="button" disabled={pending || !approvalNote.trim() || study.spend.cost_unavailable}
              onClick={() => update("approve", { note: approvalNote })}>Approve candidate</button>
          </>}
          {study.approval && <>
            <p>Approved · {study.approval.note}</p>
            {study.promoted_revision_id ? <p className="notice" role="status">Approved prompt saved as a target revision.</p> :
              <button type="button" disabled={busy} onClick={() => void perform(async () => {
                const target = await post<Target>(`${path}/${study.id}/promote`, token);
                onPromote(target);
                setRefresh((previous) => previous + 1);
              })}>Save approved target revision</button>}
          </>}
        </section>}
      </>}
    </div>}
  </details>;
}

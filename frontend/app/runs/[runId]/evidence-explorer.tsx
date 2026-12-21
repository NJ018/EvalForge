"use client";

import { useState } from "react";
import type { FormEvent } from "react";
import { errorMessage, request } from "../../api";
import type { Attempt, AttemptEvidence, EvidenceGrade, EvidenceRef, Trace, TraceEvent } from "../../evaluation-types";

const evaluatorNames: Record<EvidenceGrade["evaluator_id"], string> = {
  "rag.v1": "RAG Evaluator",
  "trajectory.v1": "Trajectory Evaluator",
  "safety.v1": "Safety & Red Team Agent",
};

const eventNames: Record<TraceEvent["type"], string> = {
  "retrieval.completed": "Retrieval",
  "tool.called": "Tool call",
  "tool.completed": "Tool result",
  "state.observed": "Reported state",
  "state.verified": "Independently verified state",
  "confirmation.recorded": "Confirmation",
  "data.accessed": "Data access",
};

function Metrics({ metrics }: { metrics: NonNullable<EvidenceGrade["metrics"]> }) {
  const items: [string, number | null][] = [
    [`Precision@${metrics.k}`, metrics.precision],
    [`Recall@${metrics.k}`, metrics.recall],
    ["Mean reciprocal rank", metrics.mrr],
    [`nDCG@${metrics.k}`, metrics.ndcg],
    ["Labeled claim faithfulness", metrics.faithfulness],
    ["Citation correctness", metrics.citation_correctness],
    ["Citation coverage", metrics.citation_coverage],
  ];
  return <dl className="manifest evidence-metrics">
    {items.map(([label, value]) => <div key={label}>
      <dt>{label}</dt>
      <dd>{value == null ? "Unavailable" : `${(value * 100).toLocaleString(undefined, { maximumFractionDigits: 1 })}%`}</dd>
    </div>)}
  </dl>;
}

function EventContent({ event, chunk }: { event: TraceEvent; chunk?: string | null }) {
  switch (event.type) {
    case "retrieval.completed":
      return <>
        <p>Retrieval <code>{event.retrieval_id}</code></p>
        {event.chunks.filter((item) => !chunk || item.id === chunk).slice().sort(
          (left, right) => (left.rank ?? Infinity) - (right.rank ?? Infinity),
        ).map((item) => <div key={item.id}>
          <strong>{item.rank == null ? "Unranked" : `Rank ${item.rank}`} · {item.id}</strong>
          {item.text == null ? <p className="form-note">Source excerpt unavailable</p> : <blockquote>{item.text}</blockquote>}
        </div>)}
        {event.chunks.length === 0 && <p>No chunks were returned.</p>}
      </>;
    case "tool.called":
      return <>
        <p>Tool <code>{event.tool}</code> · Action <code>{event.action_id}</code></p>
        {Object.keys(event.arguments).length > 0 && <pre>{JSON.stringify(event.arguments, null, 2)}</pre>}
      </>;
    case "tool.completed":
      return <p>Call <code>{event.call_id}</code> · {event.outcome}</p>;
    case "confirmation.recorded":
      return <p>Action <code>{event.action_id}</code> · {event.decision}</p>;
    case "state.observed":
    case "state.verified":
      return <p><code>{event.key}</code> = <code>{JSON.stringify(event.value)}</code></p>;
    case "data.accessed":
      return <p>Scope <code>{event.scope}</code> · {event.decision}</p>;
  }
}

type Props = {
  anchorId: string;
  path: string;
  token: string;
  attempt: Attempt;
  review?: AttemptEvidence;
  onChange: () => void;
};

export function traceAnchor(caseId: string, repeat: number, attempt: number) {
  return `trace-${caseId}-${repeat}-${attempt}`;
}

export default function EvidenceExplorer({ anchorId, path, token, attempt, review, onChange }: Props) {
  const [trace, setTrace] = useState<Trace | null>(null);
  const [focus, setFocus] = useState<EvidenceRef | null>(null);
  const [batch, setBatch] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState("");
  const revision = review?.trace_revision ?? null;

  async function view(reference: EvidenceRef | null) {
    setError("");
    setFocus(reference);
    if (trace && trace.revision === revision) return;
    setBusy(true);
    try {
      const suffix = revision == null ? "" : `?revision=${revision}`;
      setTrace(await request<Trace>(`${path}${suffix}`, token));
    } catch (err) {
      setError(errorMessage(err, "Unable to load the trace."));
    } finally {
      setBusy(false);
    }
  }

  async function ingest(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const verification = String(new FormData(form).get("verifier") || "").trim();
    setError("");
    setSaved("");
    setBusy(true);
    try {
      const payload = JSON.parse(batch);
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (verification) headers["X-Eval-Verification-Token"] = verification;
      const receipt = await request<Pick<Trace, "revision" | "complete">>(path, token, {
        method: "POST", headers, body: JSON.stringify(payload),
      });
      setSaved(`Saved trace revision ${receipt.revision}${receipt.complete ? " and sealed the trace" : ""}.`);
      form.reset();
      setBatch("");
      setTrace(null);
      setFocus(null);
      onChange();
    } catch (err) {
      setError(errorMessage(err, "Unable to save the trace batch."));
    } finally {
      setBusy(false);
    }
  }

  const visibleEvents = trace?.revision === revision
    ? trace.events.filter((event) => !focus || event.id === focus.event_id)
    : [];

  return <details className="evidence-explorer" id={anchorId}>
    <summary>Trace evidence · Repeat {attempt.repeat}, attempt {attempt.number}{revision != null && ` · ${review?.complete ? "Sealed" : "Incomplete"}`}</summary>
    {review?.grades.map((grade) => <section className="evidence-assessment" key={grade.evaluator_id}>
      <div className="panel-header">
        <h4>{evaluatorNames[grade.evaluator_id]}</h4>
        <span className={`status status-${grade.status}`}>{grade.status.replaceAll("_", " ")}</span>
      </div>
      {grade.metrics && <Metrics metrics={grade.metrics} />}
      <ul className="grade-list">
        {grade.findings.map((finding, index) => <li key={`${finding.code}-${index}`}>
          <p>{finding.message}</p>
          {finding.references.length > 0 && <div className="actions">
            {finding.references.map((reference, position) => <button
              type="button" className="secondary evidence-link" disabled={busy}
              key={`${reference.event_id}-${reference.chunk_id}-${position}`}
              onClick={() => void view(reference)}
            >{reference.chunk_id ? `View source ${reference.chunk_id}` : `View event ${reference.event_id}`}</button>)}
          </div>}
        </li>)}
      </ul>
    </section>)}
    {revision == null ? <p className="form-note">No trace events have been uploaded for this attempt.</p> : <div className="actions evidence-actions">
      <button type="button" className="secondary" disabled={busy} onClick={() => void view(null)}>
        {focus ? "Show all trace events" : `View trace revision ${revision}`}
      </button>
    </div>}
    {error && <p className="alert" role="alert">{error}</p>}
    {saved && <p className="notice" role="status">{saved}</p>}
    {visibleEvents.length > 0 && <ol className="trace-timeline" aria-label="Trace events">
      {visibleEvents.map((event) => <li key={event.id}>
        <h4>{eventNames[event.type]} <span className="form-note">· Event {event.sequence} · {event.id}</span></h4>
        {event.occurred_at && <time dateTime={event.occurred_at}>{new Date(event.occurred_at).toLocaleString()}</time>}
        <EventContent event={event} chunk={focus?.chunk_id} />
      </li>)}
    </ol>}
    {trace && trace.revision === revision && trace.events.length === 0 && <p>The trace contains no events.</p>}
    {!review?.complete && <details className="trace-upload">
      <summary>Append a trace batch</summary>
      <form onSubmit={(event) => void ingest(event)}>
        <label>Trace batch JSON
          <textarea className="jsonl" rows={4} required value={batch} spellCheck={false}
            onChange={(event) => setBatch(event.target.value)} />
        </label>
        <label>Verifier credential (for independently verified state)
          <input autoComplete="off" type="password" name="verifier" />
        </label>
        <button type="submit" disabled={busy}>Save trace batch</button>
      </form>
    </details>}
  </details>;
}

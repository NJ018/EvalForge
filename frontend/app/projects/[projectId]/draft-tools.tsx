"use client";

import { useState } from "react";
import { errorMessage, post } from "../../api";
import type { Catalog, DatasetCase } from "../../evaluation-types";

type Review = {
  cases: { case_id: string; recommendation: "accepted" | "needs_review" | "rejected"; issues: string[] }[];
};

type DraftToolsProps = {
  projectPath: string;
  token: string;
  models: Catalog["models"];
  targetRevision: string;
  datasetText: string;
  onUseDraft: (jsonl: string) => void;
};

export default function DraftTools({
  projectPath, token, models, targetRevision, datasetText, onUseDraft,
}: DraftToolsProps) {
  const [model, setModel] = useState("");
  const [objective, setObjective] = useState("");
  const [requirements, setRequirements] = useState("");
  const [source, setSource] = useState("");
  const [plan, setPlan] = useState("");
  const [count, setCount] = useState(5);
  const [draft, setDraft] = useState("");
  const [notes, setNotes] = useState<string[]>([]);
  const [review, setReview] = useState<Review | null>(null);
  const [includeExamples, setIncludeExamples] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const modelId = model || models[0]?.id;

  async function perform(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (err) {
      setError(errorMessage(err, "Unable to prepare the draft."));
    } finally {
      setBusy(false);
    }
  }

  function readPlan() {
    try {
      return JSON.parse(plan);
    } catch {
      throw new Error("Enter a valid JSON plan.");
    }
  }

  return (
    <details className="panel draft-panel">
      <summary>Draft an evaluation plan or dataset</summary>
      <div className="target-fields">
        <p className="form-note">Review the suggested plan and cases before importing a dataset version.</p>
        <label htmlFor="draft-model">Drafting model</label>
        <select id="draft-model" value={modelId} onChange={(event) => setModel(event.target.value)}>
          {models.map((entry) => <option key={entry.id} value={entry.id}>{entry.display_name ?? entry.id}</option>)}
        </select>
        {error && <p role="alert" className="alert">{error}</p>}
        <label htmlFor="draft-objective">Evaluation objective</label>
        <textarea id="draft-objective" rows={2} value={objective} maxLength={3000}
          onChange={(event) => setObjective(event.target.value)} />
        <label htmlFor="draft-requirements">Requirements (optional)</label>
        <textarea id="draft-requirements" rows={2} value={requirements} maxLength={8000}
          onChange={(event) => setRequirements(event.target.value)} />
        <button type="button" disabled={busy || !modelId || !objective.trim() || !targetRevision}
          onClick={() => void perform(async () => {
            const result = await post<object>(`${projectPath}/drafts/plan`, token, {
              model_id: modelId, objective, requirements, target_revision_id: targetRevision,
            });
            setPlan(JSON.stringify(result, null, 2));
          })}>Draft plan for selected target</button>
        {plan && <>
          <label htmlFor="review-plan">Plan draft (editable)</label>
          <textarea id="review-plan" className="jsonl" spellCheck={false} rows={12} value={plan}
            onChange={(event) => setPlan(event.target.value)} />
        </>}
        <label htmlFor="draft-source">Source material (optional)</label>
        <textarea id="draft-source" rows={3} value={source} maxLength={8000}
          onChange={(event) => setSource(event.target.value)} />
        {plan && <>
          <label htmlFor="draft-count">Number of candidate cases</label>
          <input id="draft-count" type="number" min={1} max={12} value={count}
            onChange={(event) => setCount(Number(event.target.value))} />
          <label className="checkbox">
            <input type="checkbox" checked={includeExamples} disabled={!datasetText || datasetText.length > 8000}
              onChange={(event) => setIncludeExamples(event.target.checked)} />
            Use current dataset text as examples
          </label>
          <button type="button" disabled={busy || !modelId || !Number.isInteger(count) || count < 1 || count > 12}
            onClick={() => void perform(async () => {
              const result = await post<{ cases: DatasetCase[]; review_notes: string[] }>(`${projectPath}/drafts/cases`, token, {
                model_id: modelId, plan: readPlan(), source_material: source, count,
                examples: includeExamples ? datasetText : "",
              });
              setDraft(result.cases.map((item) => JSON.stringify(item)).join("\n"));
              setNotes(result.review_notes);
              setReview(null);
            })}>Generate candidate cases</button>
        </>}
        {draft && <>
          <label htmlFor="review-cases">Case draft (editable JSONL)</label>
          <textarea id="review-cases" className="jsonl" spellCheck={false} rows={7} value={draft}
            onChange={(event) => { setDraft(event.target.value); setReview(null); }} />
          {!!notes.length && <ul>{notes.map((note, index) => <li key={index}>{note}</li>)}</ul>}
        </>}
        <div className="actions">
          <button type="button" className="secondary" disabled={busy || !modelId || !(draft || datasetText).trim()}
            onClick={() => void perform(async () => {
              setReview(null);
              const editedPlan = plan ? readPlan() : undefined;
              setReview(await post<Review>(`${projectPath}/drafts/review`, token, {
                model_id: modelId, jsonl: draft || datasetText, source_material: source, rubric: editedPlan?.rubric ?? "",
              }));
            })}>{draft ? "Validate draft cases" : "Validate dataset editor cases"}</button>
          {draft && <button type="button" className="secondary" disabled={busy}
            onClick={() => { onUseDraft(draft); document.getElementById("jsonl")?.focus(); }}>
            Copy cases to dataset editor
          </button>}
        </div>
        {review && <ul className="grade-list" aria-label="Dataset review">
          {review.cases.map((item) => <li key={item.case_id}>
            <strong>{item.case_id}</strong> · {item.recommendation.replaceAll("_", " ")}
            {item.issues.map((issue, index) => <p key={index}>{issue}</p>)}
          </li>)}
        </ul>}
      </div>
    </details>
  );
}

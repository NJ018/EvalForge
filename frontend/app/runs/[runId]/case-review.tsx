"use client";

import { useState } from "react";
import type { FormEvent } from "react";
import { errorMessage, post, request, saveDownload } from "../../api";
import type { CaseReview, ReviewDecision } from "../../evaluation-types";

export default function ReviewPanel({ casePath, token }: { casePath: string; token: string }) {
  const [review, setReview] = useState<CaseReview | null>(null);
  const [decision, setDecision] = useState<ReviewDecision>("needs_review");
  const [note, setNote] = useState("");
  const [draft, setDraft] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  function loadReview(value: CaseReview | null) {
    setReview(value);
    setDecision(value?.decision ?? "needs_review");
    setNote(value?.note ?? "");
    setDraft(value?.regression_draft ? JSON.stringify(value.regression_draft) : "");
    setLoaded(true);
  }

  async function perform(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (err) {
      setError(errorMessage(err, "Unable to update the failure review."));
    } finally {
      setBusy(false);
    }
  }

  async function reload() {
    await perform(async () => loadReview(await request<CaseReview | null>(`${casePath}/review`, token)));
  }

  function saveReview(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void perform(async () => {
      const value = await post<CaseReview>(`${casePath}/review`, token, {
        expected_revision: review?.revision ?? 0, decision, note,
      });
      setReview(value);
      setNote(value.note);
      setNotice("Saved the failure review.");
    });
  }

  async function saveDraft(jsonl?: string) {
    await perform(async () => {
      if (!review) return;
      const value = await post<CaseReview>(`${casePath}/regression-draft`, token, {
        expected_revision: review.revision, jsonl,
      });
      loadReview(value);
      setNotice(jsonl ? "Saved the edited regression draft." : "Created a regression draft for review.");
    });
  }

  return <details className="case-review"
    onToggle={(event) => { if (event.currentTarget.open && !loaded && !busy) void reload(); }}>
    <summary>Review failure{review ? ` · ${review.decision.replaceAll("_", " ")}` : ""}</summary>
    {error && <p role="alert" className="alert">{error}</p>}
    {notice && <p role="status" className="notice">{notice}</p>}
    {busy && !loaded && <p>Loading review…</p>}
    {loaded && <>
      <form onSubmit={saveReview}>
        <label>Review decision
          <select value={decision} onChange={(event) => setDecision(event.target.value as ReviewDecision)}>
            <option value="needs_review">Needs review</option>
            <option value="confirmed">Confirmed failure</option>
            <option value="dismissed">Dismissed</option>
          </select>
        </label>
        <label>Review notes (optional)
          <textarea rows={3} maxLength={2000} value={note} onChange={(event) => setNote(event.target.value)} />
        </label>
        <div className="actions">
          <button type="submit" disabled={busy}>Save failure review</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => void reload()}>Reload review</button>
        </div>
      </form>
      {review?.decision === "confirmed" && !review.regression_draft && <button type="button"
        className="secondary" disabled={busy} onClick={() => void saveDraft()}>Create regression draft</button>}
      {review?.regression_draft && <div className="target-fields regression-draft">
        <label>Regression draft JSONL
          <textarea className="jsonl" rows={6} value={draft} spellCheck={false}
            readOnly={review.decision !== "confirmed"}
            onChange={(event) => setDraft(event.target.value)} />
        </label>
        <p className="form-note">Import the saved JSONL through the dataset editor when the draft is ready.</p>
        {review.decision === "confirmed" && <div className="actions">
          <button type="button" className="secondary" disabled={busy || !draft.trim()}
            onClick={() => void saveDraft(draft)}>Save regression draft</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => {
            const item = review.regression_draft;
            if (item) saveDownload(new Blob([JSON.stringify(item) + "\n"], { type: "application/x-ndjson" }), `${item.id}.jsonl`);
          }}>Download saved draft</button>
        </div>}
      </div>}
    </>}
    {!loaded && !busy && error && <button type="button" className="secondary" onClick={() => void reload()}>Reload review</button>}
  </details>;
}

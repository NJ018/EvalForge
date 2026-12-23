"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { download, errorMessage, request } from "../../api";
import { amount } from "../../costs";
import type { RunReport } from "../../evaluation-types";
import { traceAnchor } from "./evidence-explorer";

function traceLink(caseId: string, repeat: number, attempt: number) {
  const target = document.getElementById(traceAnchor(caseId, repeat, attempt));
  if (target instanceof HTMLDetailsElement) target.open = true;
}

function displayMetric(value: number | string | null, unit: string) {
  if (value == null) return "Unavailable";
  return `${Number(value).toLocaleString(undefined, { maximumFractionDigits: 6 })}${unit}`;
}

type Props = { runId: string; token: string; baseline: string; refresh: number };

export default function ReportPanel({ runId, token, baseline, refresh }: Props) {
  const [report, setReport] = useState<RunReport | null>(null);
  const [error, setError] = useState("");
  const [downloadError, setDownloadError] = useState("");
  const [busy, setBusy] = useState(false);
  const [retry, setRetry] = useState(0);
  const query = baseline ? `?baseline_run_id=${encodeURIComponent(baseline)}` : "";

  useEffect(() => {
    const controller = new AbortController();
    request<RunReport>(`/runs/${runId}/report${query}`, token, { signal: controller.signal })
      .then((result) => {
        if (controller.signal.aborted) return;
        setReport(result);
        setError("");
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setReport(null);
        setError(errorMessage(err, "Unable to load the run report."));
      });
    return () => controller.abort();
  }, [runId, token, query, refresh, retry]);

  async function exportReport(format: "json" | "markdown") {
    setBusy(true);
    setDownloadError("");
    try {
      const params = new URLSearchParams({ format });
      if (baseline) params.set("baseline_run_id", baseline);
      await download(`/runs/${runId}/report/export?${params}`, token,
        `evalforge-report-${runId}.${format === "json" ? "json" : "md"}`);
    } catch (err) {
      setDownloadError(errorMessage(err, "Unable to download the sanitized report."));
    } finally {
      setBusy(false);
    }
  }

  return <section className="panel target-fields" aria-labelledby="report-heading">
    <div className="panel-header">
      <h2 id="report-heading">Failure analysis and report</h2>
      <div className="actions">
        <button type="button" className="secondary" disabled={busy || !report}
          onClick={() => void exportReport("markdown")}>Download report Markdown</button>
        <button type="button" className="secondary" disabled={busy || !report}
          onClick={() => void exportReport("json")}>Download report JSON</button>
      </div>
    </div>
    {error && <>
      <p role="alert" className="alert">{error}</p>
      <button type="button" className="secondary" onClick={() => setRetry((value) => value + 1)}>Retry report</button>
    </>}
    {downloadError && <p role="alert" className="alert">{downloadError}</p>}
    {!report && !error && <p>Loading run report…</p>}
    {report && <>
      <p className="form-note">Report downloads use case aliases and include aggregate metrics and failure summaries.</p>
      <dl className="manifest report-stats">
        <div><dt>Cases</dt><dd>{report.cases.total}</dd></div>
        <div><dt>Passed</dt><dd>{report.cases.passed}</dd></div>
        <div><dt>Failed</dt><dd>{report.cases.failed}</dd></div>
        <div><dt>Errors</dt><dd>{report.cases.errors}</dd></div>
        <div><dt>Skipped</dt><dd>{report.cases.skipped}</dd></div>
        <div><dt>Graded repeats</dt><dd>{report.release.fully_graded_repeats} of {report.release.planned_repeats}</dd></div>
      </dl>
      {report.comparison && <section className="report-comparison">
        <h3>Change from baseline</h3>
        <Link href={`/runs/${report.comparison.baseline_run_id}`}>View reported baseline</Link>
        <dl className="manifest report-stats">
          <div><dt>Changed cases</dt><dd>{report.comparison.changed_cases.length}</dd></div>
          <div><dt>Regressions</dt><dd>{report.comparison.regressed_case_ids.length}</dd></div>
          <div><dt>Improvements</dt><dd>{report.comparison.improved_case_ids.length}</dd></div>
          <div><dt>New critical failures</dt><dd>{report.comparison.new_critical_failure_ids.length}</dd></div>
          <div><dt>Pass rate change</dt><dd>{displayMetric(report.comparison.pass_rate_delta * 100, " pp")}</dd></div>
          <div><dt>Grading coverage change</dt><dd>{displayMetric(report.comparison.grading_coverage_delta == null ? null : report.comparison.grading_coverage_delta * 100, " pp")}</dd></div>
          <div><dt>Estimated cost change</dt><dd>{report.comparison.cost_delta_usd == null ? "Unavailable" : `${amount(report.comparison.cost_delta_usd)} USD`}</dd></div>
          <div><dt>Average target latency change</dt><dd>{displayMetric(report.comparison.latency_delta_ms, " ms")}</dd></div>
        </dl>
        {report.comparison.regressed_case_ids.length > 0 && <div className="report-links">
          {report.comparison.regressed_case_ids.map((id) => <a href={`#case-${id}`} key={id}>{id}</a>)}
        </div>}
      </section>}
      {report.findings.length === 0 ? <p>No failure findings were recorded.</p> : (
        <ul className="grade-list" aria-label="Failure clusters">
          {report.findings.map((finding) => <li key={finding.code}>
            <div className="panel-header">
              <strong className="finding-category">{finding.category} · {finding.affected_case_ids.length} affected cases</strong>
              {finding.severity === "critical" && <span className="status status-blocked">Critical</span>}
            </div>
            <p>{finding.observation}</p>
            {finding.affected_case_ids.length > 0 && <div className="report-links">
              {finding.affected_case_ids.map((id) => <a href={`#case-${id}`} key={id}>{id}</a>)}
            </div>}
            {finding.hypothesis && <p><strong>Hypothesis</strong> · {finding.hypothesis} <span className="form-note">({finding.confidence} confidence)</span></p>}
            {finding.suggested_experiment && <p><strong>Follow-up experiment</strong> · {finding.suggested_experiment}</p>}
            {finding.evidence.some((item) => item.trace_revision != null) && <details>
              <summary>Trace references</summary>
              <div className="report-links">
                {finding.evidence.map((item, index) => {
                  const { case_id: id, repeat, attempt, trace_revision: revision } = item;
                  return id && repeat != null && attempt != null && revision != null ? <a
                    key={index} href={`#${traceAnchor(id, repeat, attempt)}`}
                    onClick={() => traceLink(id, repeat, attempt)}
                  >{id} · {item.chunk_id ?? item.event_id ?? item.check_id ?? "trace"} · revision {revision}</a> : null;
                })}
              </div>
            </details>}
          </li>)}
        </ul>
      )}
    </>}
  </section>;
}

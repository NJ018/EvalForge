"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import type { ChangeEvent, FormEvent } from "react";
import { AccessForm, useAccess } from "../../access";
import type { Project } from "../../access";
import { errorMessage, post, request } from "../../api";
import type { Catalog, Dataset, HttpTargetOptions, Run, Target } from "../../evaluation-types";
import {
  createSubmissionGuard,
  datasetSubmission,
  selectionAfterDatasetImport,
  selectionAfterTargetSave,
  targetSubmission,
} from "../../submission";
import DraftTools from "./draft-tools";
import CalibrationPanel from "./calibration-panel";
import OptimizationPanel from "./optimization-panel";

const sampleRubric = "Award full credit when the response matches the reference answer. Abstain when the reference is missing.";
const samplePaths = {
  outputs: "/fixtures/five-cases.jsonl",
  rag: "/fixtures/rag-evidence.jsonl",
  agent: "/fixtures/agent-evidence.jsonl",
  development: "/fixtures/prompt-development.jsonl",
  held_out: "/fixtures/prompt-held-out.jsonl",
};

export default function ProjectEvaluation({ projectId }: { projectId: string }) {
  const { token, projects } = useAccess();
  const project = projects.find((item) => item.id === projectId);
  return (
    <>
      <Link className="back-link" href="/">Projects</Link>
      <h1>{project?.name ?? "Project evaluation"}</h1>
      {!token ? <AccessForm /> : project ? (
        <EvaluationWorkspace key={projectId} project={project} token={token} />
      ) : <p role="alert" className="alert">Project not found.</p>}
    </>
  );
}

function EvaluationWorkspace({ project, token }: { project: Project; token: string }) {
  const router = useRouter();
  const projectPath = `/projects/${project.id}`;
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [targetId, setTargetId] = useState("");
  const [targetType, setTargetType] = useState<"model" | "http">("model");
  const [datasetId, setDatasetId] = useState("");
  const [targetRevision, setTargetRevision] = useState("");
  const [datasetVersion, setDatasetVersion] = useState("");
  const [jsonl, setJsonl] = useState("");
  const [rubric, setRubric] = useState("");
  const [useJudge, setUseJudge] = useState(false);
  const [judgeModel, setJudgeModel] = useState("");
  const [submission] = useState(createSubmissionGuard);
  const judgeModels = catalog?.models.filter((model) => model.supports_structured_output) ?? [];
  const selectedTarget = catalog?.targets.find((item) => item.revision_id === targetRevision);

  function registerRevision(revised: Target) {
    setCatalog((current) => current && { ...current, targets: [revised, ...current.targets] });
    setTargetRevision(revised.revision_id);
  }

  useEffect(() => {
    const controller = new AbortController();
    request<Catalog>(`${projectPath}/evaluation`, token, { signal: controller.signal })
      .then(setCatalog)
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(errorMessage(err, "Unable to load the project."));
      });
    return () => controller.abort();
  }, [projectPath, token]);

  async function perform(action: () => Promise<void>) {
    // Drop a repeated submit that arrives before the busy state disables the form.
    await submission.run(async () => {
      setBusy(true);
      setError("");
      setNotice("");
      try {
        await action();
      } catch (err) {
        setError(errorMessage(err, "Unable to complete the request."));
      } finally {
        setBusy(false);
      }
    });
  }

  function saveTarget(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void perform(async () => {
      const options = targetType === "http" ? { http: {
        endpoint_id: String(form.get("endpoint")),
        messages_field: String(form.get("messages-field")),
        case_id_field: String(form.get("case-id-field")) || null,
        response_path: String(form.get("response-path")),
        timeout_seconds: Number(form.get("http-timeout")),
      } satisfies HttpTargetOptions } : {
        model_id: form.get("model"),
        system_prompt: String(form.get("system-prompt") ?? "").trim() || null,
        constraints: String(form.get("constraints") ?? "").split("\n").map((line) => line.trim()).filter(Boolean),
      };
      const { path, body } = targetSubmission(projectPath, targetId, options, form.get("name"));
      const revised = await post<Target>(path, token, body);
      registerRevision(revised);
      const selection = selectionAfterTargetSave(revised);
      setTargetId(selection.targetId);
      setTargetType(selection.targetType);
      setNotice(`Saved ${revised.name} revision ${revised.version}.`);
    });
  }

  function importDataset(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void perform(async () => {
      const { path, body } = datasetSubmission(projectPath, datasetId, jsonl, form.get("name"));
      const imported = await post<Dataset>(path, token, body);
      setCatalog((current) => current && { ...current, datasets: [imported, ...current.datasets] });
      const selection = selectionAfterDatasetImport(imported);
      setDatasetId(selection.datasetId);
      if (selection.datasetVersion) setDatasetVersion(selection.datasetVersion);
      setNotice(`Imported ${imported.case_count} cases into ${imported.name} v${imported.version}.`);
    });
  }

  function loadSample(kind: keyof typeof samplePaths) {
    void perform(async () => {
      const response = await fetch(samplePaths[kind]);
      if (!response.ok) throw new Error("Unable to load the example dataset.");
      setJsonl(await response.text());
      setJudgeModel("mock/fixture-v1");
      setUseJudge(kind === "outputs");
      setRubric(sampleRubric);
    });
  }

  function readFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.currentTarget.files?.[0];
    if (!file) return;
    event.currentTarget.value = "";
    void perform(async () => {
      if (file.size > 256_000) throw new Error("JSONL exceeds the 256 KB limit.");
      setJsonl(new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer()));
    });
  }

  function queueRun(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void perform(async () => {
      const run = await post<Run>(`${projectPath}/runs`, token, {
        target_revision_id: targetRevision,
        dataset_version_id: datasetVersion,
        judge: useJudge ? {
          model_id: judgeModel || judgeModels[0]?.id,
          rubric,
          pass_threshold: Number(form.get("threshold")),
        } : null,
        execution: {
          repeats_per_case: Number(form.get("repeats")),
          max_attempts: Number(form.get("attempts")),
        },
        budget: {
          max_duration_seconds: form.get("time-budget") ? Number(form.get("time-budget")) : null,
          max_cost_usd: form.get("cost-budget") || null,
        },
        release: { minimum_pass_rate: Number(form.get("release-threshold")) / 100 },
        baseline_run_id: form.get("baseline") || null,
      });
      router.push(`/runs/${run.id}`);
    });
  }

  if (!catalog) return error ? <p className="alert" role="alert">{error}</p> : <p>Loading project…</p>;
  const latestTarget = catalog.targets.find((item) => item.target_id === targetId);
  const http = latestTarget?.http;

  return (
    <div className="evaluation-stack">
      {project.description && <p className="project-description">{project.description}</p>}
      {error && <p className="alert" role="alert">{error}</p>}
      {notice && <p className="notice" role="status">{notice}</p>}
      <div className="evaluation-grid">
        <form className="panel" onSubmit={saveTarget}>
          <h2>Evaluation target</h2>
          <label htmlFor="target">Target</label>
          <select id="target" value={targetId} onChange={(event) => {
            const id = event.target.value;
            setTargetId(id);
            setTargetType(catalog.targets.find((item) => item.target_id === id)?.http ? "http" : "model");
          }}>
            <option value="">New target</option>
            {Array.from(new Map(catalog.targets.map((item) => [item.target_id, item.name]))).map(
              ([id, name]) => <option key={id} value={id}>{name}</option>,
            )}
          </select>
          {!targetId && <>
            <label htmlFor="target-name">Target name</label>
            <input id="target-name" name="name" maxLength={120} required />
          </>}
          <label htmlFor="target-type">Target type</label>
          <select id="target-type" value={targetType} onChange={(event) => setTargetType(event.target.value === "http" ? "http" : "model")}>
            <option value="model">Direct model</option>
            <option value="http" disabled={catalog.http_endpoint_ids.length === 0 && !http}>HTTP endpoint</option>
          </select>
          {targetType === "model" ? <div className="target-fields" key={`model-${targetId}`}>
            <label htmlFor="target-model">Model</label>
            <select id="target-model" name="model" defaultValue={latestTarget?.model_id ?? undefined}>
              {catalog.models.map((model) => <option key={model.id} value={model.id}>{model.display_name ?? model.id}</option>)}
            </select>
            <details>
              <summary>System prompt settings</summary>
              <div className="target-fields evidence-actions">
                <label htmlFor="system-prompt">System prompt (optional)</label>
                <textarea id="system-prompt" name="system-prompt" rows={4} maxLength={8000} defaultValue={latestTarget?.system_prompt} />
                <label htmlFor="constraints">Fixed constraints (one per line)</label>
                <textarea id="constraints" name="constraints" rows={3} maxLength={4008} defaultValue={latestTarget?.constraints?.join("\n")} />
              </div>
            </details>
          </div> : <div className="target-fields" key={`http-${targetId}`}>
            <label htmlFor="target-endpoint">Approved endpoint</label>
            <select id="target-endpoint" name="endpoint"
              defaultValue={http && catalog.http_endpoint_ids.includes(http.endpoint_id) ? http.endpoint_id : ""} required>
              <option value="">Select an approved endpoint</option>
              {catalog.http_endpoint_ids.map((id) => <option key={id}>{id}</option>)}
            </select>
            <label htmlFor="messages-field">Messages field</label>
            <input id="messages-field" name="messages-field" defaultValue={http?.messages_field ?? "messages"} maxLength={64} required />
            <label htmlFor="case-id-field">Case ID field (optional)</label>
            <input id="case-id-field" name="case-id-field" defaultValue={http?.case_id_field ?? ""} maxLength={64} />
            <label htmlFor="response-path">Response path</label>
            <input id="response-path" name="response-path" defaultValue={http?.response_path ?? "response"} maxLength={200} required />
            <label htmlFor="http-timeout">Timeout in seconds</label>
            <input id="http-timeout" name="http-timeout" type="number" min="1" max="60" defaultValue={http?.timeout_seconds ?? 30} required />
          </div>}
          <button disabled={busy || (targetType === "http" && !catalog.http_endpoint_ids.length)}>
            {targetId ? "Save target revision" : "Register target"}
          </button>
        </form>
        <form className="panel" onSubmit={importDataset}>
          <h2>Import dataset</h2>
          <label htmlFor="dataset">Dataset</label>
          <select id="dataset" value={datasetId} onChange={(event) => setDatasetId(event.target.value)}>
            <option value="">New dataset</option>
            {Array.from(new Map(catalog.datasets.map((item) => [item.dataset_id, item.name]))).map(
              ([id, name]) => <option key={id} value={id}>{name}</option>,
            )}
          </select>
          {!datasetId && <>
            <label htmlFor="dataset-name">Dataset name</label>
            <input id="dataset-name" name="name" maxLength={120} required />
          </>}
          <label htmlFor="jsonl-file">JSONL file</label>
          <input id="jsonl-file" type="file" accept=".jsonl,.ndjson,application/x-ndjson,text/plain" onChange={readFile} disabled={busy} />
          <label htmlFor="jsonl">JSONL cases</label>
          <textarea id="jsonl" className="jsonl" rows={5} maxLength={256000} value={jsonl}
            onChange={(event) => setJsonl(event.target.value)} required spellCheck={false} />
          <div className="actions">
            <button disabled={busy}>Import dataset version</button>
            <button type="button" className="secondary" disabled={busy} onClick={() => loadSample("outputs")}>
              Load five-case example
            </button>
          </div>
          <details>
            <summary>Trace evaluation examples</summary>
            <div className="actions evidence-actions">
              <button type="button" className="secondary" disabled={busy} onClick={() => loadSample("rag")}>
                Load RAG example
              </button>
              <button type="button" className="secondary" disabled={busy} onClick={() => loadSample("agent")}>
                Load agent and safety example
              </button>
            </div>
          </details>
          <details>
            <summary>Prompt optimization examples</summary>
            <div className="actions evidence-actions">
              <button type="button" className="secondary" disabled={busy} onClick={() => loadSample("development")}>
                Load development prompt example
              </button>
              <button type="button" className="secondary" disabled={busy} onClick={() => loadSample("held_out")}>
                Load held-out prompt example
              </button>
            </div>
          </details>
        </form>
      </div>

      <div className="evaluation-grid">
        <form className="panel" onSubmit={queueRun}>
          <h2>New evaluation</h2>
          <label htmlFor="revision">Target revision</label>
          <select id="revision" value={targetRevision} required onChange={(event) => setTargetRevision(event.target.value)}>
            <option value="">Select a target revision</option>
            {catalog.targets.map((item) => <option key={item.revision_id} value={item.revision_id}>
              {item.name} · v{item.version} · {item.model_id ?? item.http?.endpoint_id}
            </option>)}
          </select>
          <label htmlFor="version">Dataset version</label>
          <select id="version" value={datasetVersion} required onChange={(event) => setDatasetVersion(event.target.value)}>
            <option value="">Select a dataset version</option>
            {catalog.datasets.filter((item) => !item.splits?.includes("held_out")).map((item) => <option key={item.version_id} value={item.version_id}>
              {item.name} · v{item.version} · {item.case_count} cases
            </option>)}
          </select>
          <p className="form-note">Exact match is required for each case.</p>
          <label className="checkbox">
            <input type="checkbox" checked={useJudge} onChange={(event) => setUseJudge(event.target.checked)} />
            Add rubric judge
          </label>
          {useJudge && <>
            <label htmlFor="judge-model">Judge model</label>
            <select id="judge-model" value={judgeModel || judgeModels[0]?.id} onChange={(event) => setJudgeModel(event.target.value)}>
              {judgeModels.map((model) => <option key={model.id} value={model.id}>{model.display_name ?? model.id}</option>)}
            </select>
            <label htmlFor="rubric">Rubric</label>
            <textarea id="rubric" rows={3} maxLength={4000} value={rubric}
              onChange={(event) => setRubric(event.target.value)} required />
            <label htmlFor="threshold">Judge pass threshold</label>
            <input id="threshold" name="threshold" type="number" min="0" max="1" step="any" defaultValue="0.7" required />
          </>}
          <details>
            <summary>Repeats, budgets, and release threshold</summary>
            <div className="target-fields">
              <label htmlFor="repeats">Independent repeats per case</label>
              <input id="repeats" name="repeats" type="number" min={1} max={5} defaultValue={1} required />
              <label htmlFor="attempts">Maximum attempts per repeat</label>
              <input id="attempts" name="attempts" type="number" min={1}
                max={selectedTarget?.http && !selectedTarget.http.supports_idempotency ? 1 : 3}
                defaultValue={1} required />
              <label htmlFor="time-budget">Time budget in seconds (optional)</label>
              <input id="time-budget" name="time-budget" type="number" min={1} max={86400} />
              <label htmlFor="cost-budget">Estimated cost limit in USD (optional)</label>
              <input id="cost-budget" name="cost-budget" type="number" min="0.00000001" max={10000}
                step="0.00000001" disabled={!!selectedTarget?.http} />
              <label htmlFor="release-threshold">Minimum planned-case pass rate (%)</label>
              <input id="release-threshold" name="release-threshold" type="number" min={0} max={100}
                step="0.1" defaultValue={100} required />
            </div>
          </details>
          <label htmlFor="baseline">Baseline (optional)</label>
          <select id="baseline" name="baseline" key={datasetVersion}>
            <option value="">Choose a baseline later</option>
            {catalog.runs.filter((run) => run.status === "completed" && run.manifest.dataset.version_id === datasetVersion)
              .map((run) => <option key={run.id} value={run.id}>
                {run.manifest.target.name} · v{run.manifest.target.version} · {new Date(run.created_at).toLocaleString()}
              </option>)}
          </select>
          <button disabled={busy || !catalog.targets.length || !catalog.datasets.length}>Queue evaluation</button>
        </form>
        <section className="panel" aria-labelledby="recent-runs">
          <h2 id="recent-runs">Recent runs</h2>
          {catalog.runs.length === 0 ? <p className="empty">No runs yet.</p> : (
            <ul className="projects">
              {catalog.runs.map((run) => <li key={run.id}>
                <Link href={`/runs/${run.id}`}>{run.manifest.dataset.name} · {run.manifest.target.name}</Link>
                <p><span className={`status status-${run.status}`}>{run.status}</span> · {new Date(run.created_at).toLocaleString()}</p>
              </li>)}
            </ul>
          )}
        </section>
      </div>
      <DraftTools projectPath={projectPath} token={token} models={judgeModels}
        targetRevision={targetRevision} datasetText={jsonl} onUseDraft={setJsonl} />
      <CalibrationPanel projectPath={projectPath} token={token} models={judgeModels} />
      <OptimizationPanel projectPath={projectPath} token={token} models={judgeModels} catalog={catalog}
        onPromote={registerRevision} />
    </div>
  );
}

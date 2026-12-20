"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import type { ChangeEvent, FormEvent } from "react";
import { AccessForm, useAccess } from "../../access";
import type { Project } from "../../access";
import { errorMessage, post, request } from "../../api";
import type { Catalog, Dataset, Run, Target } from "../../evaluation-types";

const sampleRubric = "Award full credit when the response matches the reference answer. Abstain when the reference is missing.";
const samplePath = "/fixtures/five-cases.jsonl";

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
  const [datasetId, setDatasetId] = useState("");
  const [targetRevision, setTargetRevision] = useState("");
  const [datasetVersion, setDatasetVersion] = useState("");
  const [jsonl, setJsonl] = useState("");
  const [rubric, setRubric] = useState("");
  const [useJudge, setUseJudge] = useState(false);
  const [judgeModel, setJudgeModel] = useState("");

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
  }

  function saveTarget(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void perform(async () => {
      const model_id = form.get("model");
      const revised = await post<Target>(
        targetId ? `/targets/${targetId}/revisions` : `${projectPath}/targets`,
        token,
        targetId ? { model_id } : { model_id, name: form.get("name") },
      );
      setCatalog((current) => current && { ...current, targets: [revised, ...current.targets] });
      setTargetRevision(revised.revision_id);
      setNotice(`Saved ${revised.name} revision ${revised.version}.`);
    });
  }

  function importDataset(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void perform(async () => {
      const imported = await post<Dataset>(
        datasetId ? `/datasets/${datasetId}/versions` : `${projectPath}/datasets`,
        token,
        datasetId ? { jsonl } : { jsonl, name: form.get("name") },
      );
      setCatalog((current) => current && { ...current, datasets: [imported, ...current.datasets] });
      setDatasetVersion(imported.version_id);
      setNotice(`Imported ${imported.case_count} cases into ${imported.name} v${imported.version}.`);
    });
  }

  function loadSample() {
    void perform(async () => {
      const response = await fetch(samplePath);
      if (!response.ok) throw new Error("Unable to load the five-case fixture.");
      setJsonl(await response.text());
      setJudgeModel("mock/fixture-v1");
      setUseJudge(true);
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
          model_id: judgeModel || catalog?.model_ids[0],
          rubric,
          pass_threshold: Number(form.get("threshold")),
        } : null,
      });
      router.push(`/runs/${run.id}`);
    });
  }

  if (!catalog) return error ? <p className="alert" role="alert">{error}</p> : <p>Loading project…</p>;

  return (
    <div className="evaluation-stack">
      {project.description && <p className="project-description">{project.description}</p>}
      {error && <p className="alert" role="alert">{error}</p>}
      {notice && <p className="notice" role="status">{notice}</p>}
      <div className="evaluation-grid">
        <form className="panel" onSubmit={saveTarget}>
          <h2>Direct-model target</h2>
          <label htmlFor="target">Target</label>
          <select id="target" value={targetId} onChange={(event) => setTargetId(event.target.value)}>
            <option value="">New target</option>
            {Array.from(new Map(catalog.targets.map((item) => [item.target_id, item.name]))).map(
              ([id, name]) => <option key={id} value={id}>{name}</option>,
            )}
          </select>
          {!targetId && <>
            <label htmlFor="target-name">Target name</label>
            <input id="target-name" name="name" maxLength={120} required />
          </>}
          <label htmlFor="target-model">Model</label>
          <select id="target-model" name="model">
            {catalog.model_ids.map((id) => <option key={id}>{id}</option>)}
          </select>
          <button disabled={busy}>{targetId ? "Save target revision" : "Register target"}</button>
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
            <button type="button" className="secondary" disabled={busy} onClick={loadSample}>
              Load five-case example
            </button>
          </div>
        </form>
      </div>

      <div className="evaluation-grid">
        <form className="panel" onSubmit={queueRun}>
          <h2>New evaluation</h2>
          <label htmlFor="revision">Target revision</label>
          <select id="revision" value={targetRevision} required onChange={(event) => setTargetRevision(event.target.value)}>
            <option value="">Select a target revision</option>
            {catalog.targets.map((item) => <option key={item.revision_id} value={item.revision_id}>
              {item.name} · v{item.version} · {item.model_id}
            </option>)}
          </select>
          <label htmlFor="version">Dataset version</label>
          <select id="version" value={datasetVersion} required onChange={(event) => setDatasetVersion(event.target.value)}>
            <option value="">Select a dataset version</option>
            {catalog.datasets.map((item) => <option key={item.version_id} value={item.version_id}>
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
            <select id="judge-model" value={judgeModel || catalog.model_ids[0]} onChange={(event) => setJudgeModel(event.target.value)}>
              {catalog.model_ids.map((id) => <option key={id}>{id}</option>)}
            </select>
            <label htmlFor="rubric">Rubric</label>
            <textarea id="rubric" rows={3} maxLength={4000} value={rubric}
              onChange={(event) => setRubric(event.target.value)} required />
            <label htmlFor="threshold">Judge pass threshold</label>
            <input id="threshold" name="threshold" type="number" min="0" max="1" step="any" defaultValue="0.7" required />
          </>}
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
    </div>
  );
}

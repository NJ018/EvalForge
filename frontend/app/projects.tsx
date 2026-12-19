"use client";

import { useState } from "react";
import type { FormEvent } from "react";

const api = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000";

type Project = {
  id: string;
  name: string;
  description: string;
  created_at: string;
};

async function request<T>(token: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(`${api}/api/v1/projects`, { ...options, headers });
  if (!response.ok) {
    const result = await response.json().catch(() => null);
    throw new Error(result?.error?.message ?? "The API could not complete the request.");
  }
  return response.json();
}

export default function Projects() {
  const [token, setToken] = useState("");
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const credential = String(form.get("token")).trim();
    setBusy(true);
    setError("");
    try {
      const items = await request<Project[]>(credential);
      setToken(credential);
      setProjects(items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to connect.");
    } finally {
      setBusy(false);
    }
  }

  async function createProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    setBusy(true);
    setError("");
    try {
      const project = await request<Project>(token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: form.get("name"), description: form.get("description") }),
      });
      setProjects((current) => [project, ...(current ?? [])]);
      formElement.reset();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to create the project.");
    } finally {
      setBusy(false);
    }
  }

  function disconnect() {
    setToken("");
    setProjects(null);
    setError("");
  }

  return (
    <>
      {error && <p className="alert" role="alert">{error}</p>}
      {projects === null ? (
        <form className="panel connect" onSubmit={connect}>
          <label htmlFor="token">Development access token</label>
          <input id="token" name="token" type="password" autoComplete="off" required />
          <button disabled={busy}>{busy ? "Connecting…" : "Connect"}</button>
        </form>
      ) : (
        <div className="project-grid">
          <section className="panel" aria-labelledby="project-list">
            <div className="panel-header">
              <h2 id="project-list">Your projects</h2>
              <button type="button" className="secondary" disabled={busy} onClick={disconnect}>
                Disconnect
              </button>
            </div>
            {projects.length === 0 ? (
              <p className="empty">No projects yet.</p>
            ) : (
              <ul className="projects">
                {projects.map((project) => (
                  <li key={project.id}>
                    <h3>{project.name}</h3>
                    {project.description && <p>{project.description}</p>}
                  </li>
                ))}
              </ul>
            )}
          </section>
          <form className="panel" onSubmit={createProject}>
            <h2>New project</h2>
            <label htmlFor="name">Name</label>
            <input id="name" name="name" maxLength={120} required />
            <label htmlFor="description">Description (optional)</label>
            <textarea id="description" name="description" maxLength={1000} rows={3} />
            <button disabled={busy}>{busy ? "Creating…" : "Create project"}</button>
          </form>
        </div>
      )}
    </>
  );
}

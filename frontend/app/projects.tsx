"use client";

import Link from "next/link";
import { useState } from "react";
import type { FormEvent } from "react";
import { AccessForm, useAccess } from "./access";
import type { Project } from "./access";
import { errorMessage, post } from "./api";

export default function Projects() {
  const { token, projects, disconnect, addProject } = useAccess();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function createProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    setBusy(true);
    setError("");
    try {
      const project = await post<Project>("/projects", token, {
        name: form.get("name"),
        description: form.get("description"),
      });
      addProject(project);
      formElement.reset();
    } catch (err) {
      setError(errorMessage(err, "Unable to create the project."));
    } finally {
      setBusy(false);
    }
  }

  if (!token) return <AccessForm />;

  return (
    <>
      {error && <p className="alert" role="alert">{error}</p>}
      <div className="project-grid">
        <section className="panel" aria-labelledby="project-list">
          <div className="panel-header">
            <h2 id="project-list">Your projects</h2>
            <button type="button" className="secondary" disabled={busy} onClick={() => {
              setError("");
              disconnect();
            }}>
              Disconnect
            </button>
          </div>
          {projects.length === 0 ? (
            <p className="empty">No projects yet.</p>
          ) : (
            <ul className="projects">
              {projects.map((project) => (
                <li key={project.id}>
                  <h3><Link href={`/projects/${project.id}`}>{project.name}</Link></h3>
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
    </>
  );
}

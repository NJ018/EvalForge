"use client";

import { createContext, useContext, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { errorMessage, request } from "./api";

export type Project = {
  id: string;
  name: string;
  description: string;
  created_at: string;
};

type Access = {
  token: string;
  projects: Project[];
  connect: (token: string) => Promise<void>;
  disconnect: () => void;
  addProject: (project: Project) => void;
};

const AccessContext = createContext<Access | null>(null);

export function AccessProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState("");
  const [projects, setProjects] = useState<Project[]>([]);

  async function connect(credential: string) {
    const items = await request<Project[]>("/projects", credential);
    setProjects(items);
    setToken(credential);
  }

  function disconnect() {
    setToken("");
    setProjects([]);
  }

  return (
    <AccessContext.Provider value={{
      token, projects, connect, disconnect,
      addProject: (project) => setProjects((current) => [project, ...current]),
    }}>
      {children}
    </AccessContext.Provider>
  );
}

export function useAccess() {
  const access = useContext(AccessContext);
  if (!access) throw new Error("AccessProvider is required.");
  return access;
}

export function AccessForm() {
  const { connect } = useAccess();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      await connect(String(form.get("token")).trim());
    } catch (err) {
      setError(errorMessage(err, "Unable to connect."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel connect" onSubmit={submit}>
      {error && <p className="alert" role="alert">{error}</p>}
      <label htmlFor="token">Development access token</label>
      <input id="token" name="token" type="password" autoComplete="off" required />
      <button disabled={busy}>{busy ? "Connecting…" : "Connect"}</button>
    </form>
  );
}

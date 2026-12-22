import type { Dataset, Target } from "./evaluation-types";

/** Runs one action at a time and ignores submissions made while one is pending. */
export function createSubmissionGuard() {
  let pending = false;
  return {
    isPending: () => pending,
    async run(action: () => Promise<void>): Promise<boolean> {
      if (pending) return false;
      pending = true;
      try {
        await action();
        return true;
      } finally {
        pending = false;
      }
    },
  };
}

type Submission = { path: string; body: object };

/** A new target needs a name. A selected target receives a revision. */
export function targetSubmission(
  projectPath: string,
  targetId: string,
  options: object,
  name: FormDataEntryValue | null,
): Submission {
  return targetId
    ? { path: `/targets/${targetId}/revisions`, body: options }
    : { path: `${projectPath}/targets`, body: { ...options, name } };
}

/** A new dataset needs a name. A selected dataset receives a version. */
export function datasetSubmission(
  projectPath: string,
  datasetId: string,
  jsonl: string,
  name: FormDataEntryValue | null,
): Submission {
  return datasetId
    ? { path: `/datasets/${datasetId}/versions`, body: { jsonl } }
    : { path: `${projectPath}/datasets`, body: { jsonl, name } };
}

/** Select the saved target so the next save adds a revision instead of a new target. */
export function selectionAfterTargetSave(target: Target): {
  targetId: string;
  targetType: "model" | "http";
} {
  return { targetId: target.target_id, targetType: target.http ? "http" : "model" };
}

/** Select the imported dataset so the next import adds a version instead of a new dataset. */
export function selectionAfterDatasetImport(dataset: Dataset): {
  datasetId: string;
  datasetVersion: string | null;
} {
  return {
    datasetId: dataset.dataset_id,
    // Held-out versions are reserved for optimization studies and cannot be queued directly.
    datasetVersion: dataset.splits?.includes("held_out") ? null : dataset.version_id,
  };
}
